"""Consent-policy governance (Master 4.2, owner decisions D6-D12).

* A policy version is a database row: immutable text once approved, its SHA-256, the approving Admin id/time/reason and a legal/privacy review reference. The DATABASE writes the audit events (trigger), so an
  approval cannot exist without its event. The environment variable `TRAINING_CONSENT_POLICY_APPROVED_VERSION` is no longer consulted for any decision.
* Approval is an authenticated Admin action that must repeat the exact version and SHA-256 and give a reason; it is refused for a draft that still contains a required placeholder.
* Adult status (D6) is an append-only attestation; the latest row wins; no row = `unknown` = not eligible.
"""

import hashlib
import re
import time
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.training_governance import AdultAttestation, ConsentPolicyEvent, ConsentPolicyVersion, StaffConsent
from app.models.user import User
from app.services.training_data.domain import DomainError

AUDIENCES = ("student", "staff")
PLACEHOLDER = re.compile(r"\[\[[A-Z_]*REQUIRED\]\]")
ADULT_STATUSES = ("adult", "minor", "unknown")


_READY = {"ok": False, "at": -1e9}


async def governance_ready(db: AsyncSession) -> bool:
    """True once the consent-governance migration (q8m3i5k7f9h1) exists in THIS database. Until then every governance read answers "nothing approved / nobody consented" instead of failing
    (the code is bind-mounted and can run before the migration is applied). A positive answer is cached for the process; a negative one is re-checked every 20 s so applying the migration needs no restart."""
    if _READY["ok"]:
        return True
    now = time.monotonic()
    if now - _READY["at"] < 20:
        return False
    ok = bool(await db.scalar(text("select to_regprocedure('training_student_consent_effective(uuid)') is not null and to_regclass('training_consent_policy_versions') is not null "
                                   "and to_regclass('training_audio_deletions') is not null and to_regclass('training_dataset_version_replacements') is not null")))
    _READY.update(ok=ok, at=now)
    return ok


def _need_governance() -> None:
    raise DomainError("schema_not_ready", "the consent-governance migration (q8m3i5k7f9h1) has not been applied to this database")


def text_sha256(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _admin(user: User) -> None:
    if user.role.value != "admin":
        raise DomainError("admin_required", "requires role admin")


def _audience(audience: str) -> str:
    if audience not in AUDIENCES:
        raise DomainError("fields_required", "audience must be 'student' or 'staff'")
    return audience


async def current_policy(db: AsyncSession, audience: str) -> ConsentPolicyVersion | None:
    """The single APPROVED policy of an audience, or None (nothing can be consented to)."""
    if not await governance_ready(db):
        return None
    return await db.scalar(select(ConsentPolicyVersion).where(ConsentPolicyVersion.audience == _audience(audience), ConsentPolicyVersion.status == "approved"))


async def get_policy(db: AsyncSession, audience: str, version: str) -> ConsentPolicyVersion | None:
    if not await governance_ready(db):
        return None
    return await db.get(ConsentPolicyVersion, (_audience(audience), version))


def policy_view(p: ConsentPolicyVersion, *, with_text: bool = True) -> dict:
    out = {"audience": p.audience, "version": p.version, "title": p.title, "sha256": p.text_sha256, "status": p.status,
           "created_by": str(p.created_by), "created_at": p.created_at, "approved_by": str(p.approved_by) if p.approved_by else None,
           "approved_at": p.approved_at, "approval_reason": p.approval_reason, "legal_review_reference": p.legal_review_reference,
           "superseded_at": p.superseded_at, "revoked_by": str(p.revoked_by) if p.revoked_by else None, "revoked_at": p.revoked_at,
           "revoke_reason": p.revoke_reason, "blocked_for_activation": bool(PLACEHOLDER.search(p.body)),
           "placeholders": sorted(set(PLACEHOLDER.findall(p.body)))}
    if with_text:
        out["text"] = p.body
    return out


async def list_policies(db: AsyncSession, audience: str | None = None) -> list[dict]:
    if not await governance_ready(db):
        return []
    q = select(ConsentPolicyVersion).order_by(ConsentPolicyVersion.audience, ConsentPolicyVersion.created_at.desc())
    if audience:
        q = q.where(ConsentPolicyVersion.audience == _audience(audience))
    return [policy_view(p, with_text=False) for p in (await db.scalars(q)).all()]


async def policy_events(db: AsyncSession, audience: str, version: str) -> list[dict]:
    if not await governance_ready(db):
        return []
    rows = (await db.scalars(select(ConsentPolicyEvent).where(ConsentPolicyEvent.audience == _audience(audience), ConsentPolicyEvent.version == version)
                             .order_by(ConsentPolicyEvent.id))).all()
    return [{"id": r.id, "at": r.ts, "event": r.event_type, "actor_user_id": str(r.actor_user_id) if r.actor_user_id else None, "detail": r.detail} for r in rows]


async def create_draft(db: AsyncSession, *, admin: User, audience: str, version: str, title: str, body: str) -> ConsentPolicyVersion:
    if not await governance_ready(db):
        _need_governance()
    _admin(admin)
    _audience(audience)
    version, title = (version or "").strip(), (title or "").strip()
    if not version or not title or not (body or "").strip():
        raise DomainError("fields_required", "version, title and text are required")
    if await get_policy(db, audience, version) is not None:
        raise DomainError("already_exists", "this policy version already exists; a text change needs a new version")
    row = ConsentPolicyVersion(audience=audience, version=version, title=title, body=body, text_sha256=text_sha256(body), status="draft", created_by=admin.id)
    db.add(row)
    await db.commit()
    return row


async def create_draft_from_proposal(db: AsyncSession, *, admin: User, audience: str, version: str) -> ConsentPolicyVersion:
    from app.services.training_data.policy_proposals import PROPOSALS

    prop = PROPOSALS.get((_audience(audience), version))
    if prop is None:
        raise DomainError("policy_not_found", "no packaged proposal for this audience/version")
    return await create_draft(db, admin=admin, audience=audience, version=version, title=prop[0], body=prop[1])


async def update_draft(db: AsyncSession, *, admin: User, audience: str, version: str, title: str, body: str) -> ConsentPolicyVersion:
    """Only a DRAFT can be edited (the database also refuses edits to approved text). The SHA-256 is recomputed."""
    if not await governance_ready(db):
        _need_governance()
    _admin(admin)
    p = await db.scalar(select(ConsentPolicyVersion).where(ConsentPolicyVersion.audience == _audience(audience), ConsentPolicyVersion.version == version).with_for_update())
    if p is None:
        raise DomainError("policy_not_found", "policy version not found")
    if p.status != "draft":
        raise DomainError("policy_not_draft", f"policy is {p.status}; an approved text is immutable - create a new version")
    if not (title or "").strip() or not (body or "").strip():
        raise DomainError("fields_required", "title and text are required")
    p.title, p.body, p.text_sha256 = title.strip(), body, text_sha256(body)
    await db.commit()
    return p


async def approve(db: AsyncSession, *, admin: User, audience: str, version: str, confirm_version: str, confirm_sha256: str,
                  reason: str, legal_review_reference: str) -> ConsentPolicyVersion:
    """The Admin must type the exact version, the exact SHA-256 shown next to the text, a reason and the legal/privacy review reference."""
    if not await governance_ready(db):
        _need_governance()
    _admin(admin)
    p = await db.scalar(select(ConsentPolicyVersion).where(ConsentPolicyVersion.audience == _audience(audience), ConsentPolicyVersion.version == version).with_for_update())
    if p is None:
        raise DomainError("policy_not_found", "policy version not found")
    if p.status == "revoked":
        raise DomainError("policy_not_draft", "this policy version was revoked and can never be approved")
    if p.status != "draft":
        raise DomainError("policy_not_draft", f"policy is already {p.status}")
    if (confirm_version or "") != p.version:
        raise DomainError("confirmation_mismatch", "the typed version does not match")
    if (confirm_sha256 or "").strip().lower() != p.text_sha256 or p.text_sha256 != text_sha256(p.body):
        raise DomainError("confirmation_mismatch", "the typed SHA-256 does not match the policy text")
    if not (reason or "").strip():
        raise DomainError("reason_required", "an approval reason is required")
    if not (legal_review_reference or "").strip():
        raise DomainError("legal_review_required", "a legal/privacy review reference is required before activation (D7)")
    if PLACEHOLDER.search(p.body):
        raise DomainError("blocked_for_activation", "the text still contains a required placeholder: " + ", ".join(sorted(set(PLACEHOLDER.findall(p.body)))))
    p.status, p.approved_by, p.approved_at = "approved", admin.id, datetime.now(UTC)
    p.approval_reason, p.legal_review_reference = reason.strip(), legal_review_reference.strip()
    await db.commit()
    return p


async def revoke(db: AsyncSession, *, admin: User, audience: str, version: str, reason: str) -> ConsentPolicyVersion:
    """Immediately blocks new grants under that version and makes every consent given under it ineffective; nothing is deleted."""
    if not await governance_ready(db):
        _need_governance()
    _admin(admin)
    p = await db.scalar(select(ConsentPolicyVersion).where(ConsentPolicyVersion.audience == _audience(audience), ConsentPolicyVersion.version == version).with_for_update())
    if p is None:
        raise DomainError("policy_not_found", "policy version not found")
    if p.status not in ("draft", "approved"):
        raise DomainError("policy_not_draft", f"policy is already {p.status}")
    if not (reason or "").strip():
        raise DomainError("reason_required", "a reason is required")
    p.status, p.revoked_by, p.revoked_at, p.revoke_reason = "revoked", admin.id, datetime.now(UTC), reason.strip()
    await db.commit()
    return p


# ---- adult attestation (D6) ---------------------------------------------------------------------------------

async def adult_status(db: AsyncSession, user_id: uuid.UUID) -> str:
    if not await governance_ready(db):
        return "unknown"
    s = await db.scalar(select(AdultAttestation.status).where(AdultAttestation.user_id == user_id).order_by(AdultAttestation.seq.desc()).limit(1))
    return s or "unknown"


ADULT_METHODS = ("staff_hr_record", "registrar_record", "in_person_id_check", "signed_declaration_checked", "synthetic_test_only")


async def attest_adult(db: AsyncSession, *, admin: User, user_id: uuid.UUID, status: str, basis: str, note: str | None = None,
                       method: str | None = None, evidence_ref: str | None = None) -> AdultAttestation:
    """Append-only verification event (owner decision D, Round 14). `adult` needs an approved METHOD and an opaque EVIDENCE REFERENCE (the evidence itself stays outside the system;
    no document, date of birth or ID number is stored). By default only Teacher/staff accounts can be marked `adult`; `minor` / `unknown` (revocation, invalidation) are always allowed.
    `synthetic_test_only` is accepted only where the scratch-test setting is on. The database trigger re-checks every rule."""
    from app.core.config import get_settings

    if not await governance_ready(db):
        _need_governance()
    _admin(admin)
    if status not in ADULT_STATUSES:
        raise DomainError("fields_required", "status must be adult, minor or unknown")
    if not (basis or "").strip():
        raise DomainError("fields_required", "the basis of the attestation is required")
    u = await db.get(User, user_id)
    if u is None or u.role.value not in ("student", "teacher"):
        raise DomainError("not_found", "student or teacher account not found")   # D6 reads "accounts": staff consent needs an adult attestation too
    settings = get_settings()
    if status == "adult":
        if method not in ADULT_METHODS:
            raise DomainError("method_required", f"an adult verification needs one of the approved methods {ADULT_METHODS}")
        if not (evidence_ref or "").strip():
            raise DomainError("evidence_ref_required", "an adult verification needs a reference to the evidence held outside the system")
        if method == "synthetic_test_only" and not settings.adult_verification_allow_synthetic:
            raise DomainError("synthetic_not_allowed", "a synthetic test verification is refused outside scratch tests")
        if u.role.value == "student" and not settings.adult_verification_student_accounts_enabled:
            raise DomainError("staff_only", "adult verification is limited to Teacher/staff accounts (owner decision D)")
        # the database trigger reads these transaction-local settings (they never outlive this transaction)
        if method == "synthetic_test_only":
            await db.execute(text("select set_config('tlearn.allow_synthetic_adult', 'on', true)"))
        if u.role.value == "student":
            await db.execute(text("select set_config('tlearn.allow_student_adult', 'on', true)"))
    row = AdultAttestation(user_id=user_id, status=status, basis=basis.strip()[:40], note=(note or None), set_by=admin.id,
                           method=method if status == "adult" else (method or None), evidence_ref=((evidence_ref or "").strip()[:80] or None))
    db.add(row)
    await db.commit()
    return row


async def list_attestations(db: AsyncSession, *, limit: int = 100) -> list[dict]:
    if not await governance_ready(db):
        return []
    latest = select(AdultAttestation.user_id, func.max(AdultAttestation.seq).label("seq")).group_by(AdultAttestation.user_id).subquery()
    rows = (await db.execute(select(AdultAttestation, User.email).join(latest, latest.c.seq == AdultAttestation.seq)
                             .outerjoin(User, User.id == AdultAttestation.user_id).order_by(AdultAttestation.seq.desc()).limit(min(max(limit, 1), 500)))).all()
    return [{"user_id": str(a.user_id), "email": e, "status": a.status, "basis": a.basis, "note": a.note, "method": a.method, "evidence_ref": a.evidence_ref,
             "set_by": str(a.set_by), "at": a.created_at} for a, e in rows]


# ---- staff consent (D10) ------------------------------------------------------------------------------------

async def staff_consent_effective(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """Latest staff consent is `granted` under the CURRENTLY approved staff policy + exact hash AND the account's latest adult attestation is `adult` (D6, D10)."""
    if not await governance_ready(db):
        return False
    return bool(await db.scalar(select(func.training_staff_consent_effective(user_id))))


async def teacher_capture_time(db: AsyncSession, sample_id: uuid.UUID):  # noqa: ANN201
    """The CAPTURE timestamp of a Teacher recording, as established by the database function `training_teacher_capture_time`.
    D9 is BLOCKED for teacher recordings (owner decision 2026-11-15): the registration/upload time (`teacher_training_recordings.created_at`, the sample time, the consent time) is NOT
    accepted as proof of when the audio was captured, and the system stores no trustworthy capture timestamp, so this is always None and every teacher recording is excluded from training.
    A future, separately approved capture-timestamp design replaces the SQL function only."""
    if not await governance_ready(db):
        return None
    return await db.scalar(select(func.training_teacher_capture_time(sample_id)))


async def student_capture_time(db: AsyncSession, submission_id: uuid.UUID):  # noqa: ANN201
    """The trusted CAPTURE timestamp of a STUDENT recording, as established by the database function `training_student_capture_time` (owner decision D2, 2026-11-15).
    The server submission / upload / registration time (`speaking_submissions.submitted_at`) is NOT proof of when the audio was recorded, and the system stores no trustworthy capture
    timestamp, so this is None and every student recording stays ineligible for training (D9 BLOCKED). A future, separately approved design replaces the SQL function only."""
    if not await governance_ready(db):
        return None
    try:
        return await db.scalar(select(func.training_student_capture_time(submission_id)))
    except Exception:  # noqa: BLE001 -- r9 not applied: no trusted capture time exists
        await db.rollback()
        return None


async def staff_recording_effective(db: AsyncSession, user_id: uuid.UUID, recorded_at) -> bool:  # noqa: ANN001
    """D9 for teacher recordings: effective staff consent AND the recording was captured at/after the approval time of the CURRENT staff policy
    (`recorded_at` = `teacher_capture_time`; unknown time = False, never guessed)."""
    if not await governance_ready(db) or recorded_at is None:
        return False
    return bool(await db.scalar(select(func.training_staff_recording_effective(user_id, recorded_at))))


async def latest_staff_consent(db: AsyncSession, user_id: uuid.UUID) -> StaffConsent | None:
    if not await governance_ready(db):
        return None
    return await db.scalar(select(StaffConsent).where(StaffConsent.user_id == user_id).order_by(StaffConsent.seq.desc()).limit(1))
