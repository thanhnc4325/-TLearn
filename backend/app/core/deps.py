import uuid
from collections.abc import Callable

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import InvalidTokenError, TokenType, decode_token
from app.db.session import get_db
from app.models.enums import AccountStatus, UserRole
from app.models.user import User

PENDING_ACTIVATION_EXCEPTION = HTTPException(
    status_code=status.HTTP_403_FORBIDDEN,
    detail="Tài khoản của bạn đang chờ Quản trị viên kích hoạt. Bạn chỉ có thể sử dụng AI Speaking Partner lúc này.",
)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)

CREDENTIALS_EXCEPTION = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Không thể xác thực thông tin đăng nhập.",
    headers={"WWW-Authenticate": "Bearer"},
)


async def get_current_user_unchecked(
    token: str | None = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    if token is None:
        raise CREDENTIALS_EXCEPTION

    try:
        payload = decode_token(token, expected_type=TokenType.ACCESS)
    except InvalidTokenError as exc:
        raise CREDENTIALS_EXCEPTION from exc

    user_id = payload.get("sub")
    if not user_id:
        raise CREDENTIALS_EXCEPTION

    user = await db.get(User, uuid.UUID(user_id))
    if user is None or not user.is_active:
        raise CREDENTIALS_EXCEPTION

    return user


async def get_current_user(user: User = Depends(get_current_user_unchecked), db: AsyncSession = Depends(get_db)) -> User:
    """Authenticated user. A STUDENT without the effective SERVICE-PROCESSING consent is refused (403 consent_required) on every endpoint
    that uses this dependency (flag CONSENT_ENFORCEMENT_ENABLED). Consent / profile-read endpoints use `get_current_user_unchecked`."""
    from app.services import consent_service

    if consent_service.enforced_for(user):
        missing = (await consent_service.state(db, user))["missing"]
        if missing:
            raise consent_service.consent_required(missing)
    return user


def require_role(*roles: UserRole) -> Callable:
    async def _dependency(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền thực hiện hành động này.",
            )
        return current_user

    return _dependency


def _assert_activated(user: User) -> None:
    """Account activation policy (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md)
    -- ADMIN is never gated by this (an Admin account is never "pending" in
    any meaningful sense); STUDENT/TEACHER must have `account_status ==
    ACTIVE`. Deliberately a plain function, not folded into `require_role`
    itself, so the ~8 AI Speaking Partner endpoints that are EXEMPT from
    this policy can keep using the original `require_role` unchanged."""
    if user.role != UserRole.ADMIN and user.account_status != AccountStatus.ACTIVE:
        raise PENDING_ACTIVATION_EXCEPTION


def require_active_role(*roles: UserRole) -> Callable:
    """Same role check as `require_role`, plus the activation check above --
    use this (not `require_role`) for every endpoint that is a "full
    Student/Teacher feature" per the activation policy. Do NOT use this for
    the AI Speaking Partner endpoints (`api/v1/speaking_sessions.py`) --
    those are the one explicit exception and must stay on `require_role`."""

    async def _dependency(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền thực hiện hành động này.",
            )
        _assert_activated(current_user)
        return current_user

    return _dependency


async def get_current_active_user(current_user: User = Depends(get_current_user)) -> User:
    """Same activation check as `require_active_role`, for the handful of
    role-agnostic endpoints (both Student and Teacher may legitimately call
    them) that still represent a gated "full feature" -- e.g. viewing lesson
    content, viewing an assignment. Use in place of a bare `get_current_user`
    on those; never on the AI Speaking Partner endpoints."""
    _assert_activated(current_user)
    return current_user
