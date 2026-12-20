"""Teacher participation consent for the AI data-labelling programme (migration j8g3e5f7b9c1).

One voluntary, Teacher-only consent, asked ONCE on the Teacher "Dữ liệu huấn luyện" page and stored in the BACKEND (never in the browser):
  * stored in the append-only `user_consents` history as consent_type `teacher_labeling` (identity = user_id, document version + SHA-256 of the exact
    text shown, status granted / declined / withdrawn, source, timestamp) and, in the same transaction, an audit event in `training_submission_events`;
  * EFFECTIVE only while the latest row is `granted` under the CURRENT document version and hash (a new text = a new version = asked again);
  * without an effective consent a Teacher sees no student recording: the queue is empty, claiming / opening / listening / editing / submitting a
    student sample is refused by the backend (`claims.can_access_sample`, `claims.list_queue`, `claims.claim_sample`);
  * withdrawal stops new work immediately; the Teacher's live claims on student samples are released (back to the queue); history is never deleted;
  * it NEVER replaces any student consent: every student-side gate (per-recording consent, AI-training consent, policy, provenance) is unchanged.

The text is the owner's text from the master execution brief (2026-12-10), kept in code like the login consents (`consent_service`).
On a database without the migration the consent cannot be recorded: `status()` reports `ready: false` and nothing is accessible (fail closed).
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import TrainingSourceType
from app.models.training_claims import TrainingReviewClaim
from app.models.training_data import TrainingSample
from app.models.training_governance import SubmissionEvent, UserConsent
from app.models.user import User
from app.services.training_data import consent_states as cst
from app.services.training_data.domain import DomainError

CONSENT_TYPE = "teacher_labeling"
SOURCE = "training_data_page"
VERSION = "2026-12-10.1"
TITLE = "THAM GIA CHƯƠNG TRÌNH GÁN NHÃN DỮ LIỆU AI"
BODY = (
    "Bạn có đồng ý tham gia chương trình xử lý và gán nhãn dữ liệu bài nói của Học viên nhằm nghiên cứu, đánh giá và cải thiện mô hình AI của TLearn không?\n"
    "\n"
    "Khi tham gia, bạn sẽ:\n"
    "- Nghe các bản ghi Speaking đủ điều kiện.\n"
    "- Kiểm tra và chỉnh sửa nội dung phiên âm.\n"
    "- Chấm điểm bài nói theo rubric.\n"
    "- Gửi kết quả cho Admin kiểm duyệt trước khi đưa vào dataset.\n"
    "\n"
    "Việc tham gia là tự nguyện. Bạn chỉ được tiếp cận dữ liệu đáp ứng điều kiện sử dụng và được bảo vệ theo chính sách TLearn."
)
SHA256 = hashlib.sha256((TITLE + "\n\n" + BODY).encode("utf-8")).hexdigest()


def document() -> dict:
    return {"type": CONSENT_TYPE, "version": VERSION, "title": TITLE, "body": BODY, "sha256": SHA256}


def _need_teacher(user: User) -> None:
    if user.role.value != "teacher":
        raise DomainError("forbidden", "requires role teacher")


async def ready(db: AsyncSession) -> bool:
    """True once migration j8g3e5f7b9c1 widened `user_consents` (the type constraint accepts `teacher_labeling`)."""
    return bool(await db.scalar(text(
        "select exists (select 1 from pg_constraint where conname = 'ck_user_consents_type' "
        "and pg_get_constraintdef(oid) like '%teacher_labeling%')")))


async def _latest(db: AsyncSession, user_id: uuid.UUID) -> UserConsent | None:
    return await db.scalar(select(UserConsent).where(UserConsent.user_id == user_id, UserConsent.consent_type == CONSENT_TYPE)
                           .order_by(UserConsent.seq.desc()).limit(1))


def _is_effective(row: UserConsent | None) -> bool:
    return bool(row and row.status == "granted" and row.document_version == VERSION and row.document_sha256 == SHA256)


async def effective(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """The Teacher's labelling consent is effective NOW. False on a database without the migration (nobody can have consented)."""
    if not await ready(db):
        return False
    return _is_effective(await _latest(db, user_id))


async def effective_at(db: AsyncSession, user_id: uuid.UUID, at: datetime) -> bool:
    """The consent was effective at `at` (the latest row recorded at or before that instant was a `granted` under the current document)."""
    if not await ready(db):
        return False
    row = await db.scalar(select(UserConsent).where(UserConsent.user_id == user_id, UserConsent.consent_type == CONSENT_TYPE,
                                                    UserConsent.created_at <= at).order_by(UserConsent.seq.desc()).limit(1))
    return _is_effective(row)


async def require_effective(db: AsyncSession, user: User) -> None:
    if user.role.value == "teacher" and not await effective(db, user.id):
        raise DomainError("labeling_consent_required", "join the AI data-labelling programme first (Teacher participation consent)")


async def status(db: AsyncSession, *, user: User) -> dict:
    _need_teacher(user)
    ok = await ready(db)
    row = await _latest(db, user.id) if ok else None
    eff = _is_effective(row)
    consent = row.status if row else "none"
    return {
        "ready": ok,
        # Consent & labeling workflow (2026-12-14): the shared state vocabulary (NOT_DECIDED / GRANTED / DECLINED / WITHDRAWN / RECONSENT_REQUIRED)
        "state": cst.derive(row.status if row else None, row.document_version if row else None, row.document_sha256 if row else None, VERSION, SHA256),
        "consent": consent,
        "consent_effective": eff,
        "consent_at": row.created_at if row else None,
        "consent_version": row.document_version if row else None,
        "needs_reconfirmation": consent == "granted" and not eff,
        # the modal is shown when there is no decision yet, or the decision was taken under an older text; a "Không tham gia" is not asked again automatically
        "should_prompt": ok and (row is None or (consent == "granted" and not eff)),
        "document": document(),
    }


async def history(db: AsyncSession, *, user: User) -> list[dict]:
    _need_teacher(user)
    if not await ready(db):
        return []
    rows = (await db.scalars(select(UserConsent).where(UserConsent.user_id == user.id, UserConsent.consent_type == CONSENT_TYPE)
                             .order_by(UserConsent.seq))).all()
    return [{"consent": r.status, "version": r.document_version, "sha256": r.document_sha256, "source": r.source, "at": r.created_at} for r in rows]


async def _record(db: AsyncSession, user: User, new_status: str, detail: dict | None = None) -> None:
    """ONE transaction: the consent row and its audit event exist together or not at all."""
    db.add(UserConsent(user_id=user.id, consent_type=CONSENT_TYPE, status=new_status, document_version=VERSION, document_sha256=SHA256, source=SOURCE))
    db.add(SubmissionEvent(event_type=f"labeling_consent_{new_status}", source_record_id=None, sample_id=None, actor_user_id=user.id, actor_kind="teacher",
                           detail={"consent_type": CONSENT_TYPE, "version": VERSION, "sha256": SHA256, **(detail or {})}))


async def _require_ready(db: AsyncSession) -> None:
    if not await ready(db):
        raise DomainError("labeling_consent_unavailable", "the Teacher participation consent is not available on this server yet (migration j8g3e5f7b9c1)")


async def grant(db: AsyncSession, *, user: User, acknowledged: bool, version: str, sha256: str) -> dict:
    _need_teacher(user)
    await _require_ready(db)
    if acknowledged is not True or version != VERSION or (sha256 or "").lower() != SHA256:
        raise DomainError("policy_mismatch", "consent must acknowledge the current document version and its exact text hash explicitly")
    await db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"labeling-consent:{user.id}"})
    if not _is_effective(await _latest(db, user.id)):     # idempotent: a double click / refresh never writes a second `granted`
        await _record(db, user, "granted")
    await db.commit()
    return await status(db, user=user)


async def decline(db: AsyncSession, *, user: User) -> dict:
    _need_teacher(user)
    await _require_ready(db)
    await db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"labeling-consent:{user.id}"})
    row = await _latest(db, user.id)
    if _is_effective(row):
        raise DomainError("consent_granted", "consent is currently granted; withdraw it instead")
    if row is None or row.status != "declined":
        await _record(db, user, "declined")
    await db.commit()
    return await status(db, user=user)


async def withdraw(db: AsyncSession, *, user: User) -> dict:
    """Stops new work at once: the live claims of this Teacher on STUDENT samples are released (the samples go back to the queue for another Teacher).
    Reviews already submitted stay as they are (their consent was effective when they were made; ingestion re-checks that). Audit history is kept."""
    _need_teacher(user)
    await _require_ready(db)
    await db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"labeling-consent:{user.id}"})
    row = await _latest(db, user.id)
    if row is None or row.status != "granted":
        await db.commit()
        return await status(db, user=user)
    live = (await db.scalars(select(TrainingReviewClaim).join(TrainingSample, TrainingSample.id == TrainingReviewClaim.sample_id).where(
        TrainingReviewClaim.teacher_user_id == user.id, TrainingReviewClaim.released_at.is_(None),
        TrainingSample.source_type == TrainingSourceType.STUDENT).with_for_update(of=TrainingReviewClaim))).all()
    now = datetime.now(UTC)
    for c in live:
        c.released_at, c.released_by, c.release_reason = now, user.id, "teacher"
    await _record(db, user, "withdrawn", {"released_claims": len(live)})
    await db.commit()
    return await status(db, user=user)


async def reviews_made_with_consent(db: AsyncSession, sample_id: uuid.UUID) -> tuple[bool, str]:
    """Ingestion policy (E2E 2026-12-09): every Teacher `submitted` review of the sample was made while that Teacher's participation consent was effective.
    A LATER withdrawal does not invalidate work already submitted (the consent covered it when it was done); work done without consent never counts."""
    from app.models.enums import TrainingReviewDecision, TrainingReviewStage
    from app.models.training_data import TrainingSampleReview

    rows = (await db.scalars(select(TrainingSampleReview).where(
        TrainingSampleReview.sample_id == sample_id, TrainingSampleReview.stage == TrainingReviewStage.TEACHER,
        TrainingSampleReview.decision == TrainingReviewDecision.SUBMITTED))).all()
    if not rows:
        return False, "no Teacher review submitted"
    for r in rows:
        if r.reviewer_user_id is None or not await effective_at(db, r.reviewer_user_id, r.created_at):
            return False, "a Teacher review was submitted without an effective participation consent"
    return True, f"{len(rows)} review(s) made under the participation consent {VERSION}"
