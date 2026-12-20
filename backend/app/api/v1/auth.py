import asyncio
import logging
import time

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core import rate_limit
from app.core.deps import get_current_user, get_current_user_unchecked
from app.db.session import get_db
from app.models.enums import AccountStatus, UserRole
from app.models.user import User
from app.schemas.user import (
    AuthResponse,
    ChangePasswordRequest,
    ConsentAcceptance,
    ConsentWithdrawRequest,
    ForgotPasswordRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    UserOut,
    UserUpdate,
)
from app.services import auth_service, consent_service
from app.services import account_audit

router = APIRouter(prefix="/auth", tags=["auth"])
settings = get_settings()

REFRESH_COOKIE_NAME = "tlearn_refresh_token"


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=settings.environment != "development",
        samesite="lax",
        max_age=settings.refresh_token_expire_days * 86400,
        path="/api/v1/auth",
    )


@router.post("/register", response_model=AuthResponse)
async def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    await rate_limit.enforce_rate_limit(
        "register:ip",
        rate_limit.client_ip(request),
        limit=settings.auth_register_max_per_ip,
        window_seconds=settings.auth_sensitive_window_seconds,
    )
    accepted = payload.consents.model_dump() if payload.consents else None
    if payload.role == UserRole.STUDENT and settings.consent_enforcement_enabled:
        # Refuse BEFORE the account exists: the service-processing box must be ticked at registration. AI training is optional and never refuses a registration.
        if not accepted or not all(accepted.get(t) is True for t in consent_service.REQUIRED_TYPES):
            raise consent_service.consent_required(list(consent_service.REQUIRED_TYPES))
    user = await auth_service.register_user(
        db,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        role=payload.role,
        account_status=AccountStatus.PENDING_ACTIVATION,
        audit_origin="self_registration",                       # G-06: recorded by the users audit trigger as actor_kind=self
        request_id=account_audit.request_id_from(request),
    )
    await consent_service.ensure_at_login(db, user, accepted, "register")
    access_token, refresh_token = await auth_service.issue_tokens(user)
    _set_refresh_cookie(response, refresh_token)
    return AuthResponse(user=UserOut.model_validate(user), token=access_token)


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    window = settings.auth_login_window_seconds
    await rate_limit.enforce_rate_limit(
        "login:ip", rate_limit.client_ip(request),
        limit=settings.auth_login_max_per_ip, window_seconds=window,
    )
    await rate_limit.enforce_rate_limit(
        "login:email", payload.email,
        limit=settings.auth_login_max_per_email, window_seconds=window,
    )
    user = await auth_service.authenticate_user(db, email=payload.email, password=payload.password)
    # A successful login clears the per-email failure counter.
    await rate_limit.clear_rate_limit("login:email", payload.email)
    # Backend gate: a student without the effective service-processing consent gets 403 and NO tokens / cookie.
    await consent_service.ensure_at_login(db, user, payload.consents.model_dump() if payload.consents else None, "login")
    access_token, refresh_token = await auth_service.issue_tokens(user)
    _set_refresh_cookie(response, refresh_token)
    return AuthResponse(user=UserOut.model_validate(user), token=access_token)


@router.post("/refresh", response_model=AuthResponse)
async def refresh(
    payload: RefreshRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    tlearn_refresh_token: str | None = Cookie(default=None),
) -> AuthResponse:
    # Cookie takes precedence (browser flow); body field is a fallback for
    # non-browser clients that can't rely on cookies.
    token = tlearn_refresh_token or payload.refresh_token
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Thiếu refresh token."
        )

    access_token, new_refresh_token, user = await auth_service.rotate_refresh_token(
        db, refresh_token=token
    )
    await consent_service.ensure_at_login(db, user, None, "login")
    _set_refresh_cookie(response, new_refresh_token)
    return AuthResponse(user=UserOut.model_validate(user), token=access_token)


@router.post("/logout")
async def logout(
    response: Response,
    tlearn_refresh_token: str | None = Cookie(default=None),
) -> dict[str, bool]:
    # Revoke the refresh token server-side (not just drop the cookie), so a copy
    # of it can no longer mint access tokens. Idempotent; invalid/missing = no-op.
    if tlearn_refresh_token:
        try:
            await auth_service.revoke_refresh_token(tlearn_refresh_token)
        except Exception:  # noqa: BLE001 -- logout must still clear the cookie
            logging.getLogger("tlearn.auth").warning("refresh revoke failed on logout")
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/api/v1/auth")
    return {"success": True}


@router.get("/consent-documents")
async def consent_documents() -> dict:
    """Public: the two documents (version, SHA-256, text) shown at login / registration. DRAFT - owner legal review pending."""
    return {"documents": consent_service.documents(), "enforced": settings.consent_enforcement_enabled}


@router.get("/consents")
async def my_consents(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user_unchecked)) -> dict:
    return {**await consent_service.state(db, current_user), "documents": consent_service.documents(), "history": await consent_service.history(db, current_user)}


@router.post("/consents/grant")
async def grant_consents(payload: ConsentAcceptance, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user_unchecked)) -> dict:
    """Re-consent (e.g. after a version change / withdrawal) for an already signed-in student."""
    for t, ok in payload.model_dump().items():
        if ok is True:
            await consent_service.record(db, current_user, t, "granted", "reconsent")
    await db.commit()
    return await consent_service.state(db, current_user)


@router.post("/consents/withdraw")
async def withdraw_consent(payload: ConsentWithdrawRequest, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user_unchecked)) -> dict:
    return await consent_service.withdraw(db, current_user, payload.consent_type, payload.reason)


@router.get("/me", response_model=UserOut)
async def me(current_user: User = Depends(get_current_user_unchecked)) -> UserOut:
    return UserOut.model_validate(current_user)


@router.patch("/me", response_model=UserOut)
async def update_me(
    payload: UserUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UserOut:
    user = await auth_service.update_profile(
        db, user=current_user, full_name=payload.full_name, avatar_url=payload.avatar_url
    )
    return UserOut.model_validate(user)


@router.post("/change-password")
async def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, bool]:
    await auth_service.change_password(
        db,
        user=current_user,
        current_password=payload.current_password,
        new_password=payload.new_password,
    )
    # change_password revoked every session; keep THIS browser signed in by
    # issuing it a fresh refresh token.
    _, refresh_token = await auth_service.issue_tokens(current_user)
    _set_refresh_cookie(response, refresh_token)
    return {"success": True}


@router.post("/forgot-password")
async def forgot_password(
    payload: ForgotPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)
) -> dict[str, str | bool]:
    started = time.monotonic()
    window = settings.auth_sensitive_window_seconds
    # Round 17 closure (R17-D07): both buckets FAIL CLOSED. If the limit cannot be enforced (Redis down, slow or returning
    # nonsense) the request is refused with a generic 503 here, BEFORE the account is looked up: no token is created or stored,
    # nothing is written to the outbox and no mail transport is called. The 503 is the same for every address (no enumeration).
    await rate_limit.enforce_rate_limit(
        "forgot:ip", rate_limit.client_ip(request),
        limit=settings.auth_forgot_max_per_ip, window_seconds=window, fail_closed=True,
    )
    await rate_limit.enforce_rate_limit(
        "forgot:email", payload.email,
        limit=settings.auth_forgot_max_per_email, window_seconds=window, fail_closed=True,
    )
    # Round 17: the response is identical whether or not the account exists (no enumeration) and never contains the token
    # (previously DEV returned `devResetToken` for existing accounts only, which revealed account existence). The link goes
    # through the mail transport: disabled by default, a local outbox file in development/test (see app/services/mail).
    await auth_service.request_password_reset(db, email=payload.email)
    # Round 17 closure (R17-D01): answer no faster than the configured floor, so an existing account's extra work is not
    # visible in the response time (measured: evidence/round17_closure/dev/forgot_password_timing.json).
    remaining = settings.password_reset_min_response_ms / 1000 - (time.monotonic() - started)
    if remaining > 0:
        await asyncio.sleep(remaining)
    return {"success": True}


@router.post("/reset-password")
async def reset_password(
    payload: ResetPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    await rate_limit.enforce_rate_limit(
        "reset:ip", rate_limit.client_ip(request),
        limit=settings.auth_reset_max_per_ip, window_seconds=settings.auth_sensitive_window_seconds,
        fail_closed=True,  # Round 17 closure: completion needs Redis anyway (session revocation); refuse early and cleanly
    )
    await auth_service.reset_password(db, token=payload.token, new_password=payload.new_password)
    return {"success": True}
