"""Master 4.2 test helpers (scratch PostgreSQL only): approve consent policies through the REAL service, attest adults, create real recordings and consents.
Everything goes through the same service/trigger path as production; nothing here bypasses a guard."""

import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, text

from app.core import config
from app.models.enums import SpeakingSubmissionStatus, TrainingConsentStatus, UserRole
from app.models.speaking import SpeakingSubmission
from app.models.training_data import TrainingConsent
from app.models.training_governance import StaffConsent
from app.models.user import User
from app.services.training_data import policy_service as pol
from app.services.training_data import service as svc

LEGAL = "TEST-LEGAL-REVIEW-REF"


async def make_admin(db, make_user=None) -> User:
    if make_user is not None:
        return await make_user(UserRole.ADMIN)
    from app.core.security import hash_password

    u = User(email=f"admin-{uuid.uuid4().hex[:8]}@example.com", hashed_password=hash_password("pw-scratch-1"), full_name="admin", role=UserRole.ADMIN)
    db.add(u)
    await db.commit()
    return u


async def approve_policy(db, admin, audience="student", *, version=None, body=None, standing=False):
    """Create + approve a NEW policy version (the previous approved one of that audience becomes `superseded`).
    `standing=True` (final security remediation G-10, migration k9h4f6a8c0d2): the draft explicitly permits standing participation
    (automatic submission) BEFORE approval; only tests of the automatic-submission mechanics ask for it."""
    version = version or f"t-{uuid.uuid4().hex[:8]}"
    body = body or f"Test policy {audience} {version}. Consent is optional and per recording."
    d = await pol.create_draft(db, admin=admin, audience=audience, version=version, title=f"Test {audience} policy", body=body)
    if standing:
        await db.execute(text("update training_consent_policy_versions set permits_standing_participation = true where audience = :a and version = :v"),
                         {"a": audience, "v": version})
        await db.commit()
    return await pol.approve(db, admin=admin, audience=audience, version=version, confirm_version=version, confirm_sha256=d.text_sha256,
                             reason="test approval", legal_review_reference=LEGAL)


async def ensure_policy(db, admin, audience="student"):
    return await pol.current_policy(db, audience) or await approve_policy(db, admin, audience)


async def ensure_adult(db, admin, student) -> None:
    if await pol.adult_status(db, student.id) != "adult":
        await pol.attest_adult(db, admin=admin, user_id=student.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="test")
        if student.role.value == "student":
            await grant_login_consents(db, student)   # a student account in normal use has both login consents (the login form requires them); tests withdraw them explicitly


def new_submission(db, user, *, status=SpeakingSubmissionStatus.COMPLETED, transcript="hello this is my answer", sid=None, submitted_at=None):
    """A real speaking submission row (audio file on disk). Not committed."""
    from conftest import sine_wav

    sid = sid or uuid.uuid4()
    rel = f"speaking/{user.id}/{sid}/original.wav"
    path = Path(config.get_settings().upload_dir) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    u = sid.int
    sine_wav(path, 0.6, 330 + u % 900, amp=6000 + (u >> 20) % 3000, jitter=(u >> 40) % 1600)
    row = SpeakingSubmission(id=sid, user_id=user.id, topic="Introduce yourself", audio_file_path=rel, status=status,
                             submitted_at=submitted_at or datetime.now(UTC),
                             transcript_text=transcript if status == SpeakingSubmissionStatus.COMPLETED else None,
                             evaluation={"overallScore": 71.5, "model": "baseline"} if status == SpeakingSubmissionStatus.COMPLETED else None)
    db.add(row)
    return row


async def grant_consent(db, student, submission_id, *, admin=None):
    """Grant through the service layer under the CURRENT approved student policy (creates the training sample)."""
    from app.services.training_data import student_consent_service as consent

    admin = admin or await make_admin(db)
    p = await ensure_policy(db, admin)
    await ensure_adult(db, admin, student)
    return await consent.grant(db, user=student, submission_id=submission_id, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256)


async def latest_consent(db, submission_id) -> TrainingConsent | None:
    return await db.scalar(select(TrainingConsent).where(TrainingConsent.source_record_id == submission_id).order_by(TrainingConsent.seq.desc()).limit(1))


async def withdraw_consent(db, student, submission_id) -> None:
    latest = await latest_consent(db, submission_id)
    await svc.record_consent(db, user=student, submission_id=submission_id, status=TrainingConsentStatus.WITHDRAWN,
                             policy_version=latest.policy_version, policy_text_sha256=latest.policy_text_sha256, owner_id=student.id)


async def grant_staff_consent(db, teacher, *, admin=None):
    admin = admin or await make_admin(db)
    await ensure_adult(db, admin, teacher)   # D6 reads "accounts": staff consent needs an Admin adult attestation too (service AND trigger)
    p = await ensure_policy(db, admin, "staff")
    db.add(StaffConsent(user_id=teacher.id, policy_version=p.version, policy_text_sha256=p.text_sha256, status=TrainingConsentStatus.GRANTED))
    await db.commit()


async def grant_labeling(db, teacher) -> None:
    """E2E (2026-12-09): the Teacher's OWN participation consent for the AI data-labelling programme, through the real service (synthetic scratch accounts only).
    No-op on a database without migration j8g3e5f7b9c1 (the tests of that state check the refusal themselves)."""
    from app.services.training_data import labeling_consent_service as lab

    if teacher.role.value == "teacher" and await lab.ready(db) and not await lab.effective(db, teacher.id):
        await lab.grant(db, user=teacher, acknowledged=True, version=lab.VERSION, sha256=lab.SHA256)


async def grant_login_consents(db, student) -> None:
    """The student's OWN two login consents (service processing + AI training), recorded exactly as the login form does (synthetic scratch accounts only)."""
    from app.services import consent_service

    for t in consent_service.TYPES:
        if not await consent_service._effective(db, student.id, t):
            await consent_service.record(db, student, t, "granted", "login")
    await db.commit()


async def revoke_all_approved(db, admin) -> None:
    """Scratch-only: leave NO approved policy (for tests of the 'not approved' state)."""
    for aud in ("student", "staff"):
        cur = await pol.current_policy(db, aud)
        if cur is not None:
            await pol.revoke(db, admin=admin, audience=aud, version=cur.version, reason="test reset")


async def counts(db, *tables) -> dict:
    return {t: (await db.execute(text(f"select count(*) from {t}"))).scalar() for t in tables}


async def consent_json(db, audience="student", **override) -> dict:
    """The JSON body a student/teacher sends to grant: the CURRENT approved version and its exact hash."""
    p = await pol.current_policy(db, audience)
    body = {"acknowledged": True, "policyVersion": p.version, "policySha256": p.text_sha256}
    body.update(override)
    return body
