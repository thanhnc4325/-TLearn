"""Teacher (staff) consent for training-task recordings (Master 4.2, D10). Separate policy (audience `staff`) and separate append-only table; a student's consent never counts here and scoring a teacher's own
audio with AI is not consent to training. A teacher-task recording needs an EFFECTIVE staff consent (granted under the currently approved staff policy and its exact hash); withdrawal is always possible."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import TrainingConsentStatus
from app.models.training_governance import StaffConsent
from app.models.user import User
from app.services.training_data import policy_service as policies
from app.services.training_data.domain import DomainError


def _need_teacher(user: User) -> None:
    if user.role.value != "teacher":
        raise DomainError("forbidden", "requires role teacher")


async def status(db: AsyncSession, *, user: User) -> dict:
    _need_teacher(user)
    policy = await policies.current_policy(db, "staff")
    latest = await policies.latest_staff_consent(db, user.id)
    effective = await policies.staff_consent_effective(db, user.id)
    consent = latest.status.value if latest else "none"
    adult = await policies.adult_status(db, user.id)
    return {
        "adult_status": adult, "eligible": adult == "adult", "ineligible_reason": None if adult == "adult" else "adult_not_verified",
        "consent": consent, "consent_at": latest.created_at if latest else None,
        "consent_policy_version": latest.policy_version if latest else None, "consent_policy_sha256": latest.policy_text_sha256 if latest else None,
        "consent_effective": effective, "needs_reconfirmation": consent == "granted" and not effective and adult == "adult",
        "can_record_for_training": effective,
        "policy": ({"version": policy.version, "title": policy.title, "text": policy.body, "sha256": policy.text_sha256,
                    "approved_at": policy.approved_at, "approved_for_use": True}
                   if policy is not None else {"version": None, "title": None, "text": None, "sha256": None, "approved_at": None, "approved_for_use": False}),
    }


async def history(db: AsyncSession, *, user: User) -> list[dict]:
    _need_teacher(user)
    rows = (await db.scalars(select(StaffConsent).where(StaffConsent.user_id == user.id).order_by(StaffConsent.seq))).all()
    return [{"consent": r.status.value, "at": r.created_at, "policy_version": r.policy_version, "policy_sha256": r.policy_text_sha256} for r in rows]


async def _record(db: AsyncSession, user: User, st: TrainingConsentStatus, version: str, sha: str) -> None:
    db.add(StaffConsent(user_id=user.id, policy_version=version, policy_text_sha256=sha, status=st))
    await db.commit()


async def grant(db: AsyncSession, *, user: User, acknowledged: bool, policy_version: str, policy_sha256: str) -> dict:
    _need_teacher(user)
    policy = await policies.current_policy(db, "staff")
    if policy is None:
        raise DomainError("policy_not_approved", "the staff consent policy has not been approved for use yet")
    if policy_version != policy.version or (policy_sha256 or "").lower() != policy.text_sha256 or acknowledged is not True:
        raise DomainError("policy_mismatch", "consent must acknowledge the current policy version and its exact text hash explicitly")
    if await policies.adult_status(db, user.id) != "adult":   # D6 ("accounts"): unknown / under-18 / not attested = not eligible
        raise DomainError("adult_not_verified", "staff consent is only open to accounts verified as adults by an Admin")
    if not await policies.staff_consent_effective(db, user.id):
        await _record(db, user, TrainingConsentStatus.GRANTED, policy.version, policy.text_sha256)
    return await status(db, user=user)


async def decline(db: AsyncSession, *, user: User) -> dict:
    _need_teacher(user)
    policy = await policies.current_policy(db, "staff")
    if policy is None:
        raise DomainError("policy_not_approved", "the staff consent policy has not been approved for use yet")
    latest = await policies.latest_staff_consent(db, user.id)
    if latest is None or latest.status == TrainingConsentStatus.WITHDRAWN or (latest.status == TrainingConsentStatus.GRANTED and not await policies.staff_consent_effective(db, user.id)):
        await _record(db, user, TrainingConsentStatus.DECLINED, policy.version, policy.text_sha256)
    elif latest.status == TrainingConsentStatus.GRANTED:
        raise DomainError("not_eligible", "consent is currently granted; withdraw it instead")
    return await status(db, user=user)


async def withdraw(db: AsyncSession, *, user: User) -> dict:
    _need_teacher(user)
    latest = await policies.latest_staff_consent(db, user.id)
    if latest is not None and latest.status == TrainingConsentStatus.GRANTED:
        await _record(db, user, TrainingConsentStatus.WITHDRAWN, latest.policy_version, latest.policy_text_sha256)
    return await status(db, user=user)


async def require_effective(db: AsyncSession, user: User) -> None:
    if await policies.adult_status(db, user.id) != "adult":
        raise DomainError("adult_not_verified", "staff consent and recording for training are only open to accounts verified as adults by an Admin")
    if not await policies.staff_consent_effective(db, user.id):
        raise DomainError("staff_consent_required", "a teacher recording for training needs your explicit staff consent under the approved staff policy")
