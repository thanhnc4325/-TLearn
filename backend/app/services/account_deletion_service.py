"""Admin account deletion (owner decisions D1-D4, 2026-12-07; migrations g5d0b2c4e6f8 + h6e1c3d5f7a9).

The DATABASE functions are the enforcement boundary:
* `admin_account_deletion_check(actor, target)`: read-only preview;
* `admin_delete_user_account(actor, target, confirm_email, operation_id)`: the only deletion path;
* `admin_account_deletion_record_refusal(actor, target, reason, operation_id)`: audit-only, records a refusal this module made itself
  (Primary Admin / protected / self / last active admin) in the append-only audit table; the database re-checks the reason is true.

This module only relays and translates. It never issues DELETE (the runtime role tl_app has no DELETE privilege on any table), has no fallback path,
and never trusts an earlier preview: every deletion call re-validates everything inside one database transaction. If the functions are missing or
not executable (e.g. the migration is not applied), every call fails safely with 503 `deletion_unavailable`.

Responses carry counts and Vietnamese explanations only: never a password hash, token, private content or audio.
"""
import json
import logging
import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.account_protection import is_deletion_protected, is_primary_admin
from app.core.config import get_settings
from app.models.identity import ArchivedIdentity
from app.models.user import User
from app.schemas.admin import (
    AccountArchiveResultOut,
    AccountDeletionCheckOut,
    AccountDeletionResultOut,
    AccountDeletionStatusOut,
    ArchivedIdentityListOut,
    ArchivedIdentityOut,
    ArchivedIdentityProvenanceOut,
)

RECOMMENDATION = "Hãy dùng “Khóa” để chặn đăng nhập, hoặc “Hạn chế lại” để giới hạn quyền của tài khoản này."

REASON_MESSAGES: dict[str, str] = {
    "ELIGIBLE": "Tài khoản đủ điều kiện xóa. Chỉ các dữ liệu được liệt kê bên dưới sẽ bị xóa cùng tài khoản.",
    "PRIMARY_ADMIN": "Đây là tài khoản quản trị chính (Primary Admin). Tài khoản này được bảo vệ tuyệt đối và không thể bị xóa.",
    "PROTECTED": "Tài khoản này được bảo vệ (do chủ dự án chỉ định) và không thể xóa.",
    "LAST_ACTIVE_ADMIN": "Không thể xóa: đây là tài khoản quản trị viên đang hoạt động cuối cùng.",
    "ADMIN_ACCOUNT": "Không thể xóa tài khoản quản trị viên bằng chức năng này.",
    "SELF_DELETE": "Bạn không thể tự xóa tài khoản của chính mình.",
    "EMAIL_MISMATCH": "Email xác nhận không khớp. Hãy nhập chính xác email của tài khoản.",
    "NOT_FOUND": "Không tìm thấy người dùng.",
    "UNKNOWN_DEPENDENCY": "Không thể xóa: cơ sở dữ liệu có liên kết tới tài khoản chưa được rà soát. Việc xóa bị chặn để an toàn.",
    "CONSENT_RECORDS": "Không thể xóa: tài khoản có lịch sử đồng ý (consent) phải được lưu giữ.",
    "AUDIT_RECORDS": "Không thể xóa: tài khoản có nhật ký kiểm toán phải được lưu giữ.",
    "CAPTURE_RECORDS": "Không thể xóa: tài khoản có bản ghi thu âm được niêm phong (capture) phải được lưu giữ.",
    "SPEAKING_RECORDS": "Không thể xóa: tài khoản có phiên luyện nói, bài nộp nói, bản ghi âm hoặc kết quả chấm điểm.",
    "SUBMISSION_RECORDS": "Không thể xóa: tài khoản có bài nộp hoặc kết quả chấm bài.",
    "SYNTHETIC_GOLD_RECORDS": "Không thể xóa: tài khoản có dữ liệu gán nhãn chuẩn (synthetic gold) phải được lưu giữ.",
    "AI_TRAINING_RECORDS": "Không thể xóa: tài khoản liên quan tới dữ liệu huấn luyện hoặc lịch sử mô hình AI.",
    "NON_EMPTY_COURSE": "Không thể xóa: giảng viên đang sở hữu khóa học có bài học, học viên hoặc dữ liệu học tập.",
    "OTHER_LEARNING_DATA": "Không thể xóa: tài khoản có dữ liệu học tập khác ngoài danh sách được phép xóa.",
}
BLOCKED_DEFAULT = "Không thể xóa: tài khoản còn dữ liệu liên kết cần được lưu giữ."

# D3 allowlist, in display order (key = table the database function deletes from).
ALLOWED_CATEGORIES: tuple[str, ...] = (
    "enrollments", "progress", "chat_sessions", "chat_messages", "student_notes", "support_requests", "password_reset_tokens", "courses",
)

DELETION_UNAVAILABLE = HTTPException(
    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    detail={"code": "deletion_unavailable", "message": "Chức năng xóa tài khoản chưa sẵn sàng trên máy chủ này."},
)
CONCURRENT_CHANGE = HTTPException(
    status_code=status.HTTP_409_CONFLICT,
    detail={"code": "CONCURRENT_CHANGE", "message": "Dữ liệu của tài khoản vừa thay đổi bởi một thao tác khác. Không có gì bị xóa. Hãy tải lại và thử lại."},
)


def _http(code: int, error: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(status_code=code, detail={"code": error, "message": message, **extra})


def _feature_gate() -> None:
    if not get_settings().admin_account_deletion_enabled:
        raise _http(status.HTTP_404_NOT_FOUND, "feature_disabled", "Tính năng xóa tài khoản chưa được bật.")


def status_out() -> AccountDeletionStatusOut:
    return AccountDeletionStatusOut(enabled=get_settings().admin_account_deletion_enabled)


def _sqlstate(exc: DBAPIError) -> str | None:
    orig = exc.orig
    for candidate in (orig, getattr(orig, "__cause__", None)):
        code = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if code:
            return str(code)
    return None


def _map_db_error(exc: DBAPIError) -> HTTPException:
    """Fail safe: nothing here ever retries a deletion another way."""
    code = _sqlstate(exc)
    text_ = str(exc.orig)
    if "ACCOUNT_DELETION_ACTOR_NOT_ADMIN" in text_:
        return _http(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bạn không có quyền thực hiện hành động này.")
    if "ACCOUNT_DELETION_OPERATION_REUSED" in text_:
        return _http(status.HTTP_409_CONFLICT, "OPERATION_REUSED", "Mã thao tác đã được dùng cho một yêu cầu khác. Hãy mở lại hộp thoại và thử lại.")
    if code in {"40001", "40P01", "55P03"} or "ACCOUNT_DELETION_CONCURRENT_CHANGE" in text_:
        return CONCURRENT_CHANGE
    if code in {"42883", "42501", "42P01"}:   # function missing / not executable / table missing: migration or grants not applied
        return DELETION_UNAVAILABLE
    return _http(status.HTTP_500_INTERNAL_SERVER_ERROR, "internal_error", "Đã có lỗi xảy ra ở máy chủ. Không có gì bị xóa.")


def _as_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    return json.loads(raw)


def _counts(obj: Any) -> dict[str, int]:
    return {str(k): int(v) for k, v in (obj or {}).items()}


_PROTECTED_REASONS = frozenset({"PRIMARY_ADMIN", "PROTECTED"})


def _api_layer_refusal(actor_id: uuid.UUID, user_id: uuid.UUID, email: str) -> str | None:
    """D2 in the API layer (defence in depth): the database function refuses these independently.
    Order matters: the Primary Admin is reported as such even when an Admin opens their own row."""
    if is_primary_admin(email):
        return "PRIMARY_ADMIN"
    if actor_id == user_id:
        return "SELF_DELETE"
    if is_deletion_protected(email):
        return "PROTECTED"
    return None


def _refusal_state(reason: str) -> str:
    return "protected" if reason in _PROTECTED_REASONS else "blocked"


async def _record_refusal(db: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, reason: str, operation_id: uuid.UUID) -> None:
    """Append the API-layer refusal to the audit table (ids + reason only). The database re-validates the actor and the reason; any failure
    here still refuses the request (the refusal never depends on the audit), but the failure is surfaced, never hidden."""
    try:
        await db.execute(
            text("SELECT public.admin_account_deletion_record_refusal(:actor, :target, :reason, :op)"),
            {"actor": actor_id, "target": user_id, "reason": reason, "op": operation_id},
        )
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _map_db_error(exc) from None


async def _load_target(db: AsyncSession, user_id: uuid.UUID) -> tuple[str, str, str]:
    user = await db.get(User, user_id)
    if user is None:
        raise _http(status.HTTP_404_NOT_FOUND, "NOT_FOUND", REASON_MESSAGES["NOT_FOUND"])
    return user.email, user.full_name, user.role.value if hasattr(user.role, "value") else str(user.role)


async def check(db: AsyncSession, *, actor: User, user_id: uuid.UUID) -> AccountDeletionCheckOut:
    _feature_gate()
    actor_id = actor.id
    email, full_name, role = await _load_target(db, user_id)
    refusal = _api_layer_refusal(actor_id, user_id, email)
    if refusal is not None:
        await db.rollback()
        state = _refusal_state(refusal)
        return AccountDeletionCheckOut(
            user_id=user_id, email=email, full_name=full_name, role=role, status=state, reason_code=refusal,
            message=REASON_MESSAGES[refusal], recommendation=None if refusal == "SELF_DELETE" else RECOMMENDATION,
            dependency_counts={"allowed": {}, "blocked": {}}, allowed_deletion_categories=[], blocked_categories=[],
        )
    try:
        raw = (await db.execute(text("SELECT public.admin_account_deletion_check(:actor, :target)"), {"actor": actor_id, "target": user_id})).scalar_one()
    except DBAPIError as exc:
        await db.rollback()
        raise _map_db_error(exc) from None
    await db.rollback()   # read-only: end the transaction, nothing was written
    result = _as_dict(raw)
    state = result.get("status")
    reason = str(result.get("reason_code") or "")
    if state == "not_found":
        raise _http(status.HTTP_404_NOT_FOUND, "NOT_FOUND", REASON_MESSAGES["NOT_FOUND"])
    if state not in {"eligible", "blocked", "protected"}:
        raise _http(status.HTTP_500_INTERNAL_SERVER_ERROR, "internal_error", "Đã có lỗi xảy ra ở máy chủ.")
    allowed = _counts(result.get("allowed_counts"))
    blocked = _counts(result.get("blocked_counts"))
    return AccountDeletionCheckOut(
        user_id=user_id,
        email=email,
        full_name=full_name,
        role=role,
        status=state,
        reason_code=reason,
        message=REASON_MESSAGES.get(reason, BLOCKED_DEFAULT),
        recommendation=None if state == "eligible" else RECOMMENDATION,
        dependency_counts={"allowed": allowed, "blocked": blocked},
        allowed_deletion_categories=[c for c in ALLOWED_CATEGORIES if allowed.get(c, 0) > 0] if state == "eligible" else [],
        blocked_categories=sorted(blocked),
    )


async def _call_delete(db: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, confirm_email: str, operation_id: uuid.UUID) -> dict[str, Any]:
    raw = (await db.execute(
        text("SELECT public.admin_delete_user_account(:actor, :target, :confirm, :op)"),
        {"actor": actor_id, "target": user_id, "confirm": confirm_email, "op": operation_id},
    )).scalar_one()
    await db.commit()   # one transaction: the deletion and its audit row commit together, or neither does
    return _as_dict(raw)


async def delete(db: AsyncSession, *, actor: User, user_id: uuid.UUID, confirm_email: str, operation_id: uuid.UUID) -> AccountDeletionResultOut:
    _feature_gate()
    actor_id = actor.id
    target = await db.get(User, user_id)
    if target is not None:
        refusal = _api_layer_refusal(actor_id, user_id, target.email)
        await db.rollback()
        if refusal is not None:
            await _record_refusal(db, actor_id, user_id, refusal, operation_id)
            raise _http(status.HTTP_409_CONFLICT, refusal, REASON_MESSAGES[refusal],
                        recommendation=None if refusal == "SELF_DELETE" else RECOMMENDATION, operationId=str(operation_id), blockedCounts={})
    try:
        result = await _call_delete(db, actor_id, user_id, confirm_email, operation_id)
    except DBAPIError as exc:
        await db.rollback()
        if _sqlstate(exc) != "23505":
            raise _map_db_error(exc) from None
        # The same operation id raced with itself and the other call committed first: replay its recorded outcome (never a second deletion).
        try:
            result = await _call_delete(db, actor_id, user_id, confirm_email, operation_id)
        except DBAPIError as exc2:
            await db.rollback()
            raise _map_db_error(exc2) from None

    state = result.get("status")
    reason = str(result.get("reason_code") or "")
    replayed = bool(result.get("replayed"))
    if state == "deleted":
        return AccountDeletionResultOut(
            status="deleted", user_id=user_id, operation_id=operation_id, deleted_counts=_counts(result.get("deleted_counts")),
            replayed=replayed, message="Đã xóa tài khoản và các dữ liệu được phép xóa kèm theo.",
        )
    message = REASON_MESSAGES.get(reason, BLOCKED_DEFAULT)
    if reason == "NOT_FOUND":
        raise _http(status.HTTP_404_NOT_FOUND, reason, message, operationId=str(operation_id))
    if reason == "EMAIL_MISMATCH":
        raise _http(status.HTTP_400_BAD_REQUEST, reason, message, operationId=str(operation_id))
    recommendation = None if reason == "SELF_DELETE" else RECOMMENDATION
    raise _http(status.HTTP_409_CONFLICT, reason, message, recommendation=recommendation, operationId=str(operation_id),
                blockedCounts=_counts(result.get("blocked_counts")))


# --- Login identity archival (migration i7f2d4e6a8b0, owner directive 2026-12-08) ----------------------------------------------------
# For an account whose history must be kept (consent, Speaking, audit, courses, AI lineage ...): the database function removes ONLY the login
# row (after sealing the contact data, retiring the e-mail and invalidating open reset tokens); every historical row keeps referencing the
# same principal id. Afterwards the live refresh tokens are revoked in Redis. An access token of the account already fails: the login row is gone.
_archive_log = logging.getLogger("tlearn.admin.account_archive")

ARCHIVE_MESSAGES: dict[str, str] = {
    "archived": "Đã lưu trữ tài khoản: tài khoản không thể đăng nhập nữa; toàn bộ dữ liệu lịch sử được giữ nguyên.",
    "already_archived": "Tài khoản này đã được lưu trữ trước đó.",
}


async def _revoke_sessions_after_archive(user_id: uuid.UUID) -> bool:
    from app.services import auth_service

    try:
        await auth_service._revoke_all_sessions_bounded(str(user_id))
        return True
    except Exception:  # noqa: BLE001 -- the login row is already gone, so no token can be used or refreshed; the failure is logged
        _archive_log.warning("account_archive_session_revocation_failed user_id=%s", user_id)
        return False


async def archive(db: AsyncSession, *, actor: User, user_id: uuid.UUID, confirm_email: str, operation_id: uuid.UUID) -> AccountArchiveResultOut:
    _feature_gate()
    actor_id = actor.id
    target = await db.get(User, user_id)
    if target is not None:
        refusal = _api_layer_refusal(actor_id, user_id, target.email)
        await db.rollback()
        if refusal is not None:
            await _record_refusal(db, actor_id, user_id, refusal, operation_id)
            raise _http(status.HTTP_409_CONFLICT, refusal, REASON_MESSAGES[refusal], operationId=str(operation_id))
    try:
        raw = (await db.execute(
            text("SELECT public.admin_archive_login_identity(:actor, :target, :confirm, :op)"),
            {"actor": actor_id, "target": user_id, "confirm": confirm_email, "op": operation_id},
        )).scalar_one()
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _map_db_error(exc) from None
    result = _as_dict(raw)
    state = str(result.get("status") or "")
    reason = str(result.get("reason_code") or "")
    if state in ARCHIVE_MESSAGES:
        revoked = await _revoke_sessions_after_archive(user_id)
        return AccountArchiveResultOut(status=state, user_id=user_id, operation_id=operation_id, replayed=bool(result.get("replayed")),
                                       sessions_revoked=revoked, message=ARCHIVE_MESSAGES[state])
    message = REASON_MESSAGES.get(reason, BLOCKED_DEFAULT)
    if reason == "NOT_FOUND":
        raise _http(status.HTTP_404_NOT_FOUND, reason, message, operationId=str(operation_id))
    if reason == "EMAIL_MISMATCH":
        raise _http(status.HTTP_400_BAD_REQUEST, reason, message, operationId=str(operation_id))
    raise _http(status.HTTP_409_CONFLICT, reason, message, operationId=str(operation_id))


async def list_archived(db: AsyncSession, *, limit: int = 200) -> ArchivedIdentityListOut:
    rows = (await db.scalars(select(ArchivedIdentity).order_by(ArchivedIdentity.archived_at.desc()).limit(min(max(limit, 1), 500)))).all()
    total = await db.scalar(select(func.count()).select_from(ArchivedIdentity)) or 0
    return ArchivedIdentityListOut(items=[ArchivedIdentityOut.model_validate(r, from_attributes=True) for r in rows], total=total)


async def provenance(db: AsyncSession, *, actor: User, principal_id: uuid.UUID) -> ArchivedIdentityProvenanceOut:
    """Authorised provenance review: an active Admin resolves an archived principal to its original e-mail / name (sealed table, read only
    through the database function, which re-checks the Admin). Logged with ids only."""
    actor_id = actor.id      # read before the rollback below expires the ORM instance
    try:
        raw = (await db.execute(text("SELECT public.admin_archived_identity_provenance(:actor, :p)"), {"actor": actor_id, "p": principal_id})).scalar_one()
    except DBAPIError as exc:
        await db.rollback()
        raise _map_db_error(exc) from None
    await db.rollback()
    result = _as_dict(raw)
    if result.get("status") != "found":
        raise _http(status.HTTP_404_NOT_FOUND, "NOT_FOUND", "Không tìm thấy danh tính đã lưu trữ.")
    _archive_log.info("archived_identity_provenance_read actor=%s principal=%s", actor_id, principal_id)
    return ArchivedIdentityProvenanceOut(**{k: v for k, v in result.items() if k != "status"})
