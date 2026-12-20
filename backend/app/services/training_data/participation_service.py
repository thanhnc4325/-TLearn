"""First-login STUDENT participation (final integration round): the standing, account-level decision to take part in AI-improvement review.

This is NOT the per-recording consent. It authorises the backend to offer the student's FUTURE completed recordings automatically; for each such recording the backend then records a per-recording
consent under the CURRENT approved policy (so every Master 4.2 guard stays in force: owner, adult attestation, exact policy version + SHA-256, recording made after the approval).

States: not_consented (never answered) / granted / declined / withdrawn. Append-only (`training_participation`); the latest row is the current decision.
  * Closing the dialog is never an answer. Declining never affects Speaking Practice or scoring.
  * A decision made under an older policy version stops being effective when a new version is approved (`needs_reconfirmation`).
  * Withdrawing stops new submissions at once AND withdraws the consent of the student's existing recordings through the normal per-recording withdrawal (samples -> withdrawn; locked datasets are flagged
    for replacement, never edited). The system never claims data was deleted or a model un-learned.
"""

import time
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import TrainingConsentStatus
from app.models.speaking import SpeakingSubmission
from app.models.training_data import TrainingConsent
from app.models.training_governance import SubmissionEvent, TrainingParticipation
from app.models.user import User
from app.services.training_data import consent_states as cst
from app.services.training_data import policy_service as policies
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError

CS = TrainingConsentStatus
SOURCES = ("first_login", "settings", cst.STUDENT_SPEAKING_ENTRY)

_READY = {"ok": False, "at": -1e9}
_ENTRY_SOURCE = {"ok": False, "at": -1e9}


async def entry_source_supported(db: AsyncSession) -> bool:
    """True once migration m3d6f8h0j2l4 lets `training_participation.source` hold `student_speaking_entry`."""
    if _ENTRY_SOURCE["ok"]:
        return True
    now = time.monotonic()
    if now - _ENTRY_SOURCE["at"] < 20:
        return False
    ok = bool(await db.scalar(text(
        "select exists (select 1 from pg_constraint where conname = 'ck_participation_source' and pg_get_constraintdef(oid) like '%student_speaking_entry%')")))
    _ENTRY_SOURCE.update(ok=ok, at=now)
    return ok


async def participation_ready(db: AsyncSession) -> bool:
    """True once the participation migration (r9n4j6l8g0i2) AND the governance migration exist in THIS database; until then everything answers "nobody participates" instead of failing."""
    if _READY["ok"]:
        return True
    now = time.monotonic()
    if now - _READY["at"] < 20:
        return False
    ok = bool(await policies.governance_ready(db)) and bool(await db.scalar(text(
        "select to_regclass('training_participation') is not null and to_regclass('training_submission_events') is not null "
        "and to_regprocedure('training_participation_effective(uuid)') is not null")))
    _READY.update(ok=ok, at=now)
    return ok


def _need_student(user: User) -> None:
    if user.role.value != "student":
        raise DomainError("forbidden", "only a student account can take part")


async def latest(db: AsyncSession, user_id: uuid.UUID) -> TrainingParticipation | None:
    if not await participation_ready(db):
        return None
    return await db.scalar(select(TrainingParticipation).where(TrainingParticipation.user_id == user_id).order_by(TrainingParticipation.seq.desc()).limit(1))


async def effective(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """Latest decision is `granted`, under the CURRENTLY approved student policy + hash, and the latest adult attestation is `adult` (one SQL function, also used by the database)."""
    if not await participation_ready(db):
        return False
    return bool(await db.scalar(select(func.training_participation_effective(user_id))))


async def status(db: AsyncSession, *, user: User) -> dict:
    _need_student(user)
    ready = await participation_ready(db)
    policy = await policies.current_policy(db, "student") if ready else None
    row = await latest(db, user.id)
    adult = await policies.adult_status(db, user.id)
    eff = await effective(db, user.id) if row is not None else False
    decision = "not_consented" if row is None else row.status.value
    stale = row is not None and row.status == CS.GRANTED and not eff and adult == "adult"
    reasons = []
    if not ready:
        reasons.append("schema_not_ready")
    if policy is None:
        reasons.append("policy_not_approved")
    if adult != "adult":
        reasons.append("adult_not_verified")
    state = cst.derive(row.status.value if row else None, row.policy_version if row else None, row.policy_text_sha256 if row else None,
                       policy.version if policy else None, policy.text_sha256 if policy else None)
    program_open = ready and policy is not None
    from app.core.config import get_settings
    from app.services.training_data.auto_submission_service import standing_participation_permitted

    # true only when a grant really makes FUTURE recordings go to Teacher review by themselves (flag ON = owner decision D-25, AND the approved policy permits it = G-10);
    # otherwise the Student sends recordings one by one. The UI must never claim an automatic hand-over that is not happening.
    auto_active = bool(program_open and get_settings().training_auto_submission_enabled and await standing_participation_permitted(db))
    return {
        "auto_submission_active": auto_active,
        "state": state, "program_open": program_open, "actions": cst.actions(state, program_open=program_open),
        # Consent & labeling workflow (2026-12-14): the dialog on the FIRST entry to Speaking. Asked only while the programme is open (an APPROVED student policy:
        # a draft text never opens it), only to an account an Admin verified as adult (nobody else could join), and never again once a decision exists
        # (except a grant under an older text = RECONSENT_REQUIRED). Declining / closing never affects Speaking.
        "show_speaking_entry_prompt": program_open and adult == "adult" and state in (cst.NOT_DECIDED, cst.RECONSENT_REQUIRED),
        "decision": decision, "decision_at": row.created_at if row else None, "decision_source": row.source if row else None,
        "decision_policy_version": row.policy_version if row else None, "decision_policy_sha256": row.policy_text_sha256 if row else None,
        "effective": eff, "needs_reconfirmation": stale, "adult_status": adult,
        "can_participate": not reasons, "reasons": reasons,
        # the first-login dialog: a policy exists and the student has never answered (or the answer was given under an older version)
        "show_onboarding": ready and policy is not None and (decision == "not_consented" or stale),
        "policy": ({"version": policy.version, "title": policy.title, "text": policy.body, "sha256": policy.text_sha256, "approved_at": policy.approved_at, "approved_for_use": True}
                   if policy is not None else {"version": None, "title": None, "text": None, "sha256": None, "approved_at": None, "approved_for_use": False}),
    }


async def history(db: AsyncSession, *, user: User) -> list[dict]:
    _need_student(user)
    if not await participation_ready(db):
        return []
    rows = (await db.scalars(select(TrainingParticipation).where(TrainingParticipation.user_id == user.id).order_by(TrainingParticipation.seq))).all()
    return [{"decision": r.status.value, "at": r.created_at, "source": r.source, "policy_version": r.policy_version, "policy_sha256": r.policy_text_sha256} for r in rows]


async def _record(db: AsyncSession, user: User, st: CS, version: str, sha: str, source: str) -> None:
    """ONE transaction: the append-only decision row and its append-only audit event (`participation_granted|declined|withdrawn`) exist together or not at all."""
    source = cst.normalize_source(source)
    if source not in SOURCES:
        raise DomainError("fields_required", "source must be first_login, settings or student_speaking_entry")
    stored = source
    if source == cst.STUDENT_SPEAKING_ENTRY and not await entry_source_supported(db):
        stored = "first_login"   # before migration m3d6f8h0j2l4 the column cannot hold the new value: the closest older source is kept and the real entry point is in the audit event
    db.add(TrainingParticipation(user_id=user.id, status=st, policy_version=version, policy_text_sha256=sha, source=stored))
    db.add(SubmissionEvent(event_type=f"participation_{st.value}", source_record_id=None, sample_id=None, actor_user_id=user.id, actor_kind="student",
                           detail={"policy_version": version, "policy_sha256": sha, "source": stored, "entry_point": source}))
    await db.commit()


async def grant(db: AsyncSession, *, user: User, acknowledged: bool, policy_version: str, policy_sha256: str, source: str = "settings") -> dict:
    _need_student(user)
    if not await participation_ready(db):
        raise DomainError("schema_not_ready", "participation is not available in this database yet")
    policy = await policies.current_policy(db, "student")
    if policy is None:
        raise DomainError("policy_not_approved", "the training-consent policy has not been approved for use yet")
    if policy_version != policy.version or (policy_sha256 or "").lower() != policy.text_sha256 or acknowledged is not True:
        raise DomainError("policy_mismatch", "participation must acknowledge the current policy version and its exact text hash explicitly")
    if await policies.adult_status(db, user.id) != "adult":
        raise DomainError("adult_not_verified", "only accounts verified as adults by an Admin can take part")
    if not await effective(db, user.id):
        await _record(db, user, CS.GRANTED, policy.version, policy.text_sha256, source)
    return await status(db, user=user)


async def decline(db: AsyncSession, *, user: User, source: str = "first_login") -> dict:
    """An explicit, append-only "no thanks"; never touches Speaking Practice or scoring. A granted participation is ended by `withdraw`."""
    _need_student(user)
    if not await participation_ready(db):
        raise DomainError("schema_not_ready", "participation is not available in this database yet")
    policy = await policies.current_policy(db, "student")
    if policy is None:
        raise DomainError("policy_not_approved", "the training-consent policy has not been approved for use yet")
    row = await latest(db, user.id)
    if row is not None and row.status == CS.GRANTED:
        if (row.policy_version, row.policy_text_sha256) != (policy.version, policy.text_sha256):
            # RECONSENT_REQUIRED answered "Tôi không tham gia lúc này": the old grant is ended the only way the database allows (a withdrawal; append-only)
            return await withdraw(db, user=user, source=source)
        raise DomainError("not_eligible", "participation is currently granted; withdraw it instead")
    if row is None or row.status != CS.DECLINED:
        await _record(db, user, CS.DECLINED, policy.version, policy.text_sha256, source)
    return await status(db, user=user)


async def withdraw_recording_consents(db: AsyncSession, user: User, *, commit: bool = True) -> int:
    """Withdraws the per-recording consent of EVERY recording of this student that still has an effective grant (append-only withdrawal rows; their samples become `withdrawn`).
    Shared by the two ways a student can say "stop": withdrawing the standing participation and withdrawing the login-level AI-training consent. `commit=False` lets the caller make it one transaction."""
    if not await policies.governance_ready(db):
        return 0                                   # a database without the governance tables has no per-recording consents to withdraw
    n = 0
    subs = (await db.scalars(select(SpeakingSubmission.id).where(SpeakingSubmission.user_id == user.id))).all()
    for sid in subs:
        c = await db.scalar(select(TrainingConsent).where(TrainingConsent.source_record_type == svc.RECORD_TYPE, TrainingConsent.source_record_id == sid)
                            .order_by(TrainingConsent.seq.desc()).limit(1))
        if c is not None and c.status == CS.GRANTED:
            await svc.record_consent(db, user=user, submission_id=sid, status=CS.WITHDRAWN, policy_version=c.policy_version,
                                     policy_text_sha256=c.policy_text_sha256, owner_id=user.id, commit=commit)
            n += 1
    return n


async def withdraw(db: AsyncSession, *, user: User, source: str = "settings") -> dict:
    """Always possible (also when the policy was revoked or superseded). Stops new submissions immediately, then withdraws the consent of every recording that still has an effective grant."""
    _need_student(user)
    row = await latest(db, user.id)
    withdrawn_recordings = 0
    if row is not None and row.status == CS.GRANTED:
        await _record(db, user, CS.WITHDRAWN, row.policy_version, row.policy_text_sha256, source)
        withdrawn_recordings = await withdraw_recording_consents(db, user)
    out = await status(db, user=user)
    out["withdrawn_recordings"] = withdrawn_recordings
    return out
