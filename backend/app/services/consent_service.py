"""Account-level student consents. Two independent purposes; only the FIRST is needed to use the service (owner directive 2026-12-15, replaces plan A for `ai_training`):

  * service_processing  processing of the student's data to provide the learning service (Speaking Practice, scoring, history).
  * ai_training         willingness that recordings MAY be considered for AI training. It does NOT make any recording training data:
                        every recording still needs the per-recording governance (consent, teacher review, Admin approval). Declining it never changes scoring.
                        It is OPTIONAL: never required to register, sign in, refresh a session or use any learning feature; every training path keeps checking it itself.

Documents live in code (version + SHA-256 of the exact text shown). The text is a DRAFT prepared for the project owner's legal review;
it is NOT legally approved. History is append-only (`user_consents`); the latest row per (user, type) is the current state.
"""
from __future__ import annotations

import hashlib
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.enums import UserRole
from app.models.training_governance import UserConsent
from app.models.user import User

SERVICE = "service_processing"
TRAINING = "ai_training"
TYPES = (SERVICE, TRAINING)
REQUIRED_TYPES = (SERVICE,)          # what the service itself needs; AI training is a separate purpose and never gates access
LEGAL_STATUS = "draft_pending_owner_legal_review"

_DOCS: dict[str, dict] = {
    SERVICE: {
        "version": "2026-11-17.1",
        "title": "Đồng ý xử lý dữ liệu để cung cấp dịch vụ học tập",
        "body": (
            "Tôi đồng ý để TLearn xử lý bản ghi âm giọng nói, bản chép lời, điểm số, nhận xét và lịch sử luyện nói của tôi "
            "nhằm cung cấp chức năng Speaking Practice (chấm điểm, phản hồi, lưu lịch sử). Dữ liệu chỉ được dùng cho mục đích này "
            "và không được chia sẻ công khai. Tôi có thể rút lại sự đồng ý trong phần Hồ sơ; khi đó tôi không thể tiếp tục sử dụng dịch vụ."
        ),
    },
    TRAINING: {
        "version": "2026-11-17.1",
        "title": "Đồng ý cho phép xem xét dữ liệu để huấn luyện AI",
        "body": (
            "Tôi đồng ý rằng bản ghi âm của tôi CÓ THỂ được xem xét để cải thiện mô hình AI chấm điểm. Đồng ý này không có nghĩa mọi bản ghi "
            "sẽ trở thành dữ liệu huấn luyện: mỗi bản ghi còn phải qua kiểm tra riêng (đồng ý theo bản ghi, giáo viên chấm, quản trị viên phê duyệt) "
            "và được ẩn danh dưới mã S-xxxx. Tôi có thể rút lại bất kỳ lúc nào; việc rút lại có hiệu lực cho các lần xử lý sau và dữ liệu đã "
            "dùng sẽ được thay thế trong các phiên bản dữ liệu mới theo quy trình thu hồi."
        ),
    },
}
for _t, _d in _DOCS.items():
    _d["type"] = _t
    _d["sha256"] = hashlib.sha256(_d["body"].encode("utf-8")).hexdigest()
    _d["legalStatus"] = LEGAL_STATUS


def documents() -> list[dict]:
    return [dict(_DOCS[t]) for t in TYPES]


def enforced_for(user: User) -> bool:
    return get_settings().consent_enforcement_enabled and user.role == UserRole.STUDENT


async def _latest(db: AsyncSession, user_id: uuid.UUID) -> dict[str, UserConsent]:
    rows = (await db.execute(select(UserConsent).where(UserConsent.user_id == user_id).order_by(UserConsent.seq))).scalars().all()
    out: dict[str, UserConsent] = {}
    for r in rows:
        out[r.consent_type] = r
    return out


async def state(db: AsyncSession, user: User) -> dict:
    latest = await _latest(db, user.id)
    items, missing = [], []
    for t in TYPES:
        row, doc = latest.get(t), _DOCS[t]
        effective = bool(row and row.status == "granted" and row.document_version == doc["version"] and row.document_sha256 == doc["sha256"])
        if not effective and t in REQUIRED_TYPES:
            missing.append(t)
        items.append({"type": t, "effective": effective, "status": row.status if row else "none", "grantedVersion": row.document_version if row else None,
                      "currentVersion": doc["version"], "versionChanged": bool(row and row.status == "granted" and not effective),
                      "recordedAt": row.created_at.isoformat() if row else None})
    return {"consents": items, "missing": missing, "complete": not missing}


def consent_required(missing: list[str]) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={
        "code": "consent_required", "message": "Bạn cần đồng ý cho TLearn xử lý dữ liệu để cung cấp dịch vụ học tập.", "missing": missing,
        "documents": [doc for doc in documents() if doc["type"] in REQUIRED_TYPES]})


async def record(db: AsyncSession, user: User, consent_type: str, new_status: str, source: str, reason: str | None = None) -> None:
    doc = _DOCS[consent_type]
    db.add(UserConsent(user_id=user.id, consent_type=consent_type, status=new_status, document_version=doc["version"],
                       document_sha256=doc["sha256"], source=source, withdrawal_reason=(reason or None) and reason[:200]))
    await db.flush()


async def ensure_at_login(db: AsyncSession, user: User, accepted: dict[str, bool] | None, source: str) -> None:
    """Backend gate. Students must have every REQUIRED consent effective; ticked boxes in this request grant the missing ones. Otherwise 403 and NO session.
    An AI-training tick sent along with a first registration / sign-in is recorded as the separate choice it is; its absence never refuses anything."""
    if not enforced_for(user):
        return
    missing = (await state(db, user))["missing"]
    if not missing:
        return
    accepted = accepted or {}
    if not all(accepted.get(t) is True for t in missing):
        raise consent_required(missing)
    latest = await _latest(db, user.id)
    optional = [t for t in TYPES if t not in REQUIRED_TYPES and accepted.get(t) is True and not (latest.get(t) and latest[t].status == "granted")]
    for t in [*missing, *optional]:
        await record(db, user, t, "granted", source)
    await db.commit()


async def withdraw(db: AsyncSession, user: User, consent_type: str, reason: str | None) -> dict:
    if consent_type not in TYPES:
        raise HTTPException(status_code=422, detail="Loại đồng ý không hợp lệ.")
    latest = (await _latest(db, user.id)).get(consent_type)
    if latest is not None and latest.status == "withdrawn":
        return await state(db, user)
    await record(db, user, consent_type, "withdrawn", "settings", reason)
    if consent_type == TRAINING:
        # Also withdraw the standing training participation (if any); per-recording consents keep their own withdrawal flow.
        await db.execute(text(
            "INSERT INTO training_participation (user_id, status, policy_version, policy_text_sha256, source) "
            "SELECT user_id, 'withdrawn', policy_version, policy_text_sha256, 'settings' FROM training_participation "
            "WHERE user_id = :u AND status = 'granted' AND seq = (SELECT max(seq) FROM training_participation WHERE user_id = :u)"), {"u": user.id})
        # Round 14 (owner decisions A/C): purposes are SEPARATE. Withdrawing AI-training consent no longer withdraws the per-recording Teacher-Review consents (Round 13 did);
        # instead every training use is refused from now on: dataset ingestion checks `ai_training_consent`, and locked versions holding this student's recordings report the blocker
        # `ai_training_consent_not_effective` and must be replaced before training.
    await db.commit()
    return await state(db, user)


async def training_consent_effective(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """Purpose "AI training" (account level): the latest `ai_training` row is `granted` under the CURRENT document version and hash. Independent of any Teacher-Review consent."""
    return await _effective(db, user_id, TRAINING)


async def service_consent_effective(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """Purpose "service processing" (account level): the latest `service_processing` row is `granted` under the CURRENT document version and hash."""
    return await _effective(db, user_id, SERVICE)


async def _effective(db: AsyncSession, user_id: uuid.UUID, consent_type: str) -> bool:
    if not await db.scalar(text("select to_regclass('user_consents') is not null")):
        return False                       # a database before the login-consent migration: nobody has consented (degrade safely, never fail)
    row = await db.scalar(select(UserConsent).where(UserConsent.user_id == user_id, UserConsent.consent_type == consent_type).order_by(UserConsent.seq.desc()).limit(1))
    doc = _DOCS[consent_type]
    return bool(row and row.status == "granted" and row.document_version == doc["version"] and row.document_sha256 == doc["sha256"])


async def history(db: AsyncSession, user: User) -> list[dict]:
    rows = (await db.execute(select(UserConsent).where(UserConsent.user_id == user.id).order_by(UserConsent.seq))).scalars().all()
    return [{"type": r.consent_type, "status": r.status, "version": r.document_version, "sha256": r.document_sha256, "source": r.source,
             "reason": r.withdrawal_reason, "at": r.created_at.isoformat()} for r in rows]
