"""Final Owner Gates (2026-12-13): gaps found by the acceptance audit, on a scratch PostgreSQL (synthetic accounts, real services, real triggers).

* `xfail(strict=True)` = a KNOWN GAP. The test states the secure behaviour; it fails today and is reported as XFAIL. When the gap is fixed the test
  passes, `strict` turns that into a failure, and the marker must be removed: it can never silently hide a regression.
* Plain tests characterise current behaviour that deviates from the target workflow, so the owner decides with facts.
See docs/governance/FINAL_TECHNICAL_GAP_ANALYSIS.md (G-04, G-05)."""
import pytest
from conftest import SCRATCH

import gold_helpers as gh
from app.models.enums import TrainingReviewDecision as Dec
from app.models.enums import TrainingSampleStatus as S
from app.models.enums import TrainingSourceType as Src
from app.models.enums import UserRole
from app.models.training_data import TrainingSample
from app.schemas.admin import AdminUserUpdate
from app.services import admin_service
from app.services.training_data import claims, ingestion_service
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError
from test_training_data_pg import mk_sample, mk_user

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}
TEXT = "hello there my friend"


async def _review(db, sample_id, teacher):
    await claims.claim_sample(db, teacher=teacher, sample_id=sample_id)
    await svc.save_revision(db, sample_id=sample_id, author=teacher, corrected_transcript=TEXT, scores=SCORES, independent=True)
    return await svc.teacher_submit(db, sample_id=sample_id, teacher=teacher)


async def _pending_admin(db):
    admin, t1, t2 = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.TEACHER)
    await gh.ensure_gold_criteria(db, admin)
    student = await mk_user(db, UserRole.STUDENT)
    s = await mk_sample(db, source=Src.STUDENT, owner=student, consent_owner=student)
    await _review(db, s.id, t1)
    await _review(db, s.id, t2)
    assert (await db.get(TrainingSample, s.id, populate_existing=True)).status == S.PENDING_ADMIN
    return admin, t1, t2, s.id


# G-04 FIXED by the final security remediation (migration k9h4f6a8c0d2 + service check): the strict xfail marker is removed, as its docstring requires.
async def test_a_reviewer_promoted_to_admin_cannot_approve_the_sample_they_reviewed(db) -> None:
    admin, t1, _t2, sid = await _pending_admin(db)
    await admin_service.update_user(db, user_id=t1.id, payload=AdminUserUpdate(role=UserRole.ADMIN))   # the real Admin path (PATCH /admin/users/{id})
    await db.refresh(t1)
    assert t1.role == UserRole.ADMIN
    with pytest.raises(DomainError) as e:
        await svc.admin_decide(db, sample_id=sid, admin=t1, decision=Dec.APPROVED, reason="self-approval attempt")
    assert e.value.code == "self_approval_forbidden"


async def test_characterisation_a_single_teacher_can_reject_a_student_recording_without_the_admin(db) -> None:
    """G-05: target workflow lists REJECTED as an Admin decision; the system ALSO lets one Teacher reject (reason required). Rejected is terminal and never ingestible."""
    t1, t2, admin = await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.ADMIN)
    student = await mk_user(db, UserRole.STUDENT)
    s = await mk_sample(db, source=Src.STUDENT, owner=student, consent_owner=student)
    sid = s.id
    await claims.claim_sample(db, teacher=t1, sample_id=sid)
    with pytest.raises(DomainError) as e:
        await svc.teacher_reject(db, sample_id=sid, teacher=t1, reason="  ")
    assert e.value.code == "reason_required"
    await db.rollback()
    await db.refresh(t1)
    out = await svc.teacher_reject(db, sample_id=sid, teacher=t1, reason="inaudible")
    assert out.status == S.REJECTED
    await db.refresh(t2)        # the commit inside teacher_reject expired every ORM object (MissingGreenlet otherwise)
    with pytest.raises(DomainError):
        await claims.claim_sample(db, teacher=t2, sample_id=sid)
    await db.rollback()
    await db.refresh(admin)
    with pytest.raises(DomainError):
        await svc.admin_decide(db, sample_id=sid, admin=admin, decision=Dec.APPROVED, reason="x")
    await db.rollback()
    res = await ingestion_service.evaluate(db, sample_id=sid, version_id=None)
    assert res["eligible"] is False and "sample_approved" in res["failed"]
