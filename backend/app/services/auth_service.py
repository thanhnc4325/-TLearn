import asyncio
import hashlib
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.rate_limit import get_redis
from app.core.security import (
    InvalidTokenError,
    TokenType,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.models.auth_security import AuthSecurityEvent, PasswordResetToken
from app.models.enums import AccountStatus, UserRole
from app.models.user import User
from app.services.mail import get_mail_transport
from app.services.mail.templates import password_reset_message

REFRESH_KEY_PREFIX = "refresh"
USER_SESSIONS_PREFIX = "user_refresh"
logger = logging.getLogger("tlearn.auth")

# Verified against when the e-mail is unknown, so a missing account costs the
# same argon2 time as a wrong password (no account-enumeration timing signal).
_DUMMY_HASH = hash_password("tlearn-dummy-password")


def _refresh_key(jti: str) -> str:
    return f"{REFRESH_KEY_PREFIX}:{jti}"


def _user_sessions_key(user_id: str) -> str:
    return f"{USER_SESSIONS_PREFIX}:{user_id}"


async def register_user(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    full_name: str,
    role: UserRole,
    account_status: AccountStatus,
    audit_actor_id: uuid.UUID | None = None,
    audit_origin: str | None = None,
    request_id: str | None = None,
) -> User:
    """`account_status` is a required kwarg, no default -- deliberately
    mirrors this codebase's existing pattern of never defaulting a
    safety-relevant choice (e.g. grading_service.grade_writing()'s required
    `chat_provider`). The two call sites must each be explicit:
    `POST /auth/register` (self-registration) passes PENDING_ACTIVATION;
    `admin_service.create_user` (Admin-created account) passes ACTIVE."""
    existing = await db.scalar(select(User).where(User.email == email))
    if existing is not None or await login_email_retired(db, email):
        # Same answer for a retired address (archived / deleted account, migration i7f2d4e6a8b0): an old identity can never come back
        # through registration or Admin creation, and the caller cannot tell the two cases apart.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email này đã được đăng ký."
        )

    user = User(
        email=email,
        hashed_password=hash_password(password),
        full_name=full_name,
        role=role,
        account_status=account_status,
    )
    from app.services import account_audit   # G-06: the users trigger records the creation with this actor / origin / request id (set BEFORE the row is added)

    await account_audit.set_context(db, actor_id=audit_actor_id, request_id=request_id, origin=audit_origin)
    db.add(user)
    try:
        await db.commit()
    except DBAPIError as exc:   # the database guard (trigger) refuses a retired address even if the check above raced
        await db.rollback()
        if "LOGIN_EMAIL_RETIRED" in str(exc.orig):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email này đã được đăng ký.") from None
        raise
    await db.refresh(user)
    return user


async def login_email_retired(db: AsyncSession, email: str) -> bool:
    """True if the address belongs to an archived or deleted login identity (SHA-256 only; tables of migration i7f2d4e6a8b0).
    Before that migration is applied the table does not exist: nothing is retired."""
    if await db.scalar(text("select to_regclass('public.retired_login_emails') is null")):
        return False
    return bool(await db.scalar(
        text("select exists (select 1 from public.retired_login_emails r"
             " where r.email_sha256 = sha256(convert_to(lower(btrim(:e)), 'UTF8')))"),
        {"e": email},
    ))


async def authenticate_user(db: AsyncSession, *, email: str, password: str) -> User:
    user = await db.scalar(select(User).where(User.email == email))
    if user is None:
        verify_password(password, _DUMMY_HASH)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Email hoặc mật khẩu không đúng."
        )
    if not verify_password(password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Email hoặc mật khẩu không đúng."
        )
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tài khoản đã bị khoá.")
    return user


async def issue_tokens(user: User) -> tuple[str, str]:
    """Returns (access_token, refresh_token). Refresh jti is stored in Redis
    for rotation/revocation; caller sets it as an httpOnly cookie."""
    settings = get_settings()

    access_token = create_access_token(str(user.id), user.role.value)
    refresh_token, jti = create_refresh_token(str(user.id))

    redis = get_redis()
    await redis.set(
        _refresh_key(jti), str(user.id), ex=settings.refresh_token_expire_days * 86400
    )
    # Per-user index of live refresh tokens, so every session can be revoked at
    # once (password change / reset).
    sessions_key = _user_sessions_key(str(user.id))
    await redis.sadd(sessions_key, jti)
    await redis.expire(sessions_key, settings.refresh_token_expire_days * 86400)
    return access_token, refresh_token


async def rotate_refresh_token(db: AsyncSession, *, refresh_token: str) -> tuple[str, str, User]:
    try:
        payload = decode_token(refresh_token, expected_type=TokenType.REFRESH)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token không hợp lệ."
        ) from exc

    jti = payload.get("jti")
    user_id = payload.get("sub")
    redis = get_redis()

    stored_user_id = await redis.get(_refresh_key(jti)) if jti else None
    if not jti or stored_user_id is None or stored_user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token đã hết hạn hoặc bị thu hồi.",
        )

    # Rotate: invalidate old jti before issuing a new pair.
    await redis.delete(_refresh_key(jti))
    await redis.srem(_user_sessions_key(user_id), jti)

    user = await db.get(User, uuid.UUID(user_id))
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Tài khoản không hợp lệ."
        )

    access_token, new_refresh_token = await issue_tokens(user)
    return access_token, new_refresh_token, user


async def revoke_refresh_token(refresh_token: str) -> None:
    try:
        payload = decode_token(refresh_token, expected_type=TokenType.REFRESH)
    except InvalidTokenError:
        return
    jti = payload.get("jti")
    if jti:
        redis = get_redis()
        await redis.delete(_refresh_key(jti))
        if payload.get("sub"):
            await redis.srem(_user_sessions_key(payload["sub"]), jti)


async def revoke_all_sessions(user_id: str) -> None:
    """Revokes every live refresh token of a user (logout everywhere)."""
    redis = get_redis()
    sessions_key = _user_sessions_key(user_id)
    for jti in await redis.smembers(sessions_key):
        await redis.delete(_refresh_key(jti))
    await redis.delete(sessions_key)


SESSION_REVOCATION_TIMEOUT_SECONDS = 5.0


class SessionRevocationUnavailable(Exception):
    pass


async def _revoke_all_sessions_bounded(user_id: str) -> None:
    """revoke_all_sessions with a time bound; any failure becomes SessionRevocationUnavailable (never a silent success)."""
    try:
        await asyncio.wait_for(revoke_all_sessions(user_id), SESSION_REVOCATION_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001
        logger.warning("session revocation unavailable (%s): password change refused", type(exc).__name__)
        raise SessionRevocationUnavailable() from exc


def _revocation_unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Chức năng này tạm thời không khả dụng. Vui lòng thử lại sau ít phút.",
        headers={"Retry-After": "60"},
    )


def _reset_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def _audit(db: AsyncSession, event: str, *, user_id: uuid.UUID | None = None, detail: str | None = None) -> None:
    """Append-only security audit. Never an e-mail address, token, token hash or IP address."""
    db.add(AuthSecurityEvent(id=uuid.uuid4(), user_id=user_id, event=event, detail=detail))


async def request_password_reset(db: AsyncSession, *, email: str) -> None:
    """Round 17. Always returns None and behaves the same towards the caller whether or not the account exists (no enumeration).
    For an existing account: earlier open reset links are invalidated, a new random token (256 bits) is created and ONLY its SHA-256 is stored,
    with an expiry; the link is handed to the configured mail transport (disabled by default; a local outbox file in development/test).
    Real e-mail is never sent by this code (no provider is configured)."""
    settings = get_settings()
    # Round 17 closure: FOR UPDATE serialises concurrent requests for the same account, so "a new request invalidates the
    # previous link" also holds under concurrency (otherwise two parallel requests could each leave an open link).
    user = await db.scalar(select(User).where(User.email == email).with_for_update())
    if user is None:
        await _audit(db, "password_reset_requested_unknown_account")
        await db.commit()
        return None

    await db.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None), PasswordResetToken.invalidated_at.is_(None))
        .values(invalidated_at=func.now())
    )
    token = secrets.token_urlsafe(32)
    db.add(PasswordResetToken(
        id=uuid.uuid4(), user_id=user.id, token_hash=_reset_token_hash(token),
        expires_at=datetime.now(UTC) + timedelta(minutes=settings.password_reset_token_minutes),
    ))
    await _audit(db, "password_reset_requested", user_id=user.id)
    await db.commit()

    reset_url = f"{settings.frontend_base_url.rstrip('/')}/reset-password?token={token}"
    message = password_reset_message(to=user.email, full_name=user.full_name, reset_url=reset_url, minutes=settings.password_reset_token_minutes)
    try:
        result = await get_mail_transport().send(message)
        sent, transport = result.sent, result.transport
    except Exception as exc:  # noqa: BLE001 -- the caller's response must not change (no enumeration); the failure is audited
        logger.warning("password reset mail failed: %s", type(exc).__name__)
        sent, transport = False, "error"
    if not sent:
        await _audit(db, "password_reset_mail_not_sent", user_id=user.id, detail=f"transport={transport}")
        await db.commit()
    return None


async def update_profile(
    db: AsyncSession, *, user: User, full_name: str | None, avatar_url: str | None
) -> User:
    if full_name is not None:
        user.full_name = full_name
    if avatar_url is not None:
        user.avatar_url = avatar_url
    await db.commit()
    await db.refresh(user)
    return user


async def change_password(
    db: AsyncSession, *, user: User, current_password: str, new_password: str
) -> None:
    if not verify_password(current_password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Mật khẩu hiện tại không đúng."
        )
    from app.services import account_audit

    await account_audit.set_context(db, actor_id=user.id, origin="password_change")   # G-06: audit row actor = the account holder
    user.hashed_password = hash_password(new_password)
    # Every other device/session must log in again with the new password. Round 17 closure (R17-D08): revoke BEFORE the
    # commit; if the sessions cannot be revoked the password is not changed (a changed password with live old sessions would
    # be the worse outcome).
    try:
        await _revoke_all_sessions_bounded(str(user.id))
    except SessionRevocationUnavailable:
        await db.rollback()
        raise _revocation_unavailable() from None
    await db.commit()


async def reset_password(db: AsyncSession, *, token: str, new_password: str) -> None:
    """Round 17. The token is valid only if its hash exists, it is not expired, not used and not invalidated. Consuming it is ONE atomic UPDATE
    (a concurrent second redemption matches no row), in the same transaction as the password change. Afterwards every other open reset link
    of the user is invalidated and every session is revoked."""
    invalid = HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Liên kết đặt lại mật khẩu không hợp lệ hoặc đã hết hạn.")
    if not token or len(token) > 256:
        raise invalid
    token_hash = _reset_token_hash(token)
    user_id = await db.scalar(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.invalidated_at.is_(None),
            PasswordResetToken.expires_at > func.now(),
        )
        .values(used_at=func.now())
        .returning(PasswordResetToken.user_id)
    )
    user = await db.get(User, user_id) if user_id is not None else None
    if user is None:
        await db.rollback()
        row = await db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash))
        reason = "unknown_token" if row is None else ("used" if row.used_at else "invalidated" if row.invalidated_at else "expired")
        await _audit(db, "password_reset_rejected", user_id=row.user_id if row is not None else None, detail=f"reason={reason}")
        await db.commit()
        raise invalid

    from app.services import account_audit

    await account_audit.set_context(db, actor_id=user.id, origin="password_reset")    # G-06: audit row actor = the token holder's account
    user.hashed_password = hash_password(new_password)
    await db.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None), PasswordResetToken.invalidated_at.is_(None))
        .values(invalidated_at=func.now())
    )
    await _audit(db, "password_reset_completed", user_id=user.id)
    # Round 17 closure (R17-D08): sessions are revoked BEFORE the commit. If that fails (Redis down or too slow) the whole
    # transaction is rolled back: the password is unchanged, the link is NOT consumed (the user can retry later), and the
    # refusal is audited. Previously the password was committed first and a Redis failure left the old sessions alive.
    try:
        await _revoke_all_sessions_bounded(str(user.id))
    except SessionRevocationUnavailable:
        uid = user.id
        await db.rollback()
        await _audit(db, "password_reset_rejected", user_id=uid, detail="reason=session_revocation_unavailable")
        await db.commit()
        raise _revocation_unavailable() from None
    await db.commit()
