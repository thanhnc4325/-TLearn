"""Round 14 owner decisions, on a scratch PostgreSQL (synthetic accounts, real services, real triggers; needs the scratch capture stand-in like the other consent tests).

B  two independent Teacher reviews for gold/training data, disagreement -> adjudication by a third Teacher, Admin keeps the final decision, nothing gold without APPROVED criteria;
D  adult verification needs an approved method + evidence reference, is limited to Teacher/staff accounts by default, and synthetic verification is refused outside scratch tests;
A/C purposes are separate: Teacher-Review consent (per recording) and AI-training consent (account level) never imply each other.
Scores here are synthetic test inputs, not human labels."""
import uuid

import pytest
from conftest import SCRATCH
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

import consent_helpers as ch
import gold_helpers as gh
from app.core.config import get_settings
from app.models.enums import TrainingReviewDecision as Dec
from app.models.enums import TrainingSampleStatus as S
from app.models.enums import TrainingSourceType as Src
from app.models.enums import TrainingTaskType as T
from app.models.enums import UserRole
from app.models.training_data import TrainingSample, TrainingSampleRevision
from app.services import consent_service
from app.services.training_data import claims, gold_review, ingestion_service, queries
from app.services.training_data import policy_service as pol
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError
from test_training_data_pg import mk_sample, mk_user

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
A_SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}
FAR = {"content": 10.0, "grammar": 5.0, "vocabulary": 5.0, "fluency": 3.0}
TEXT = "hello there my friend"


async def _student_sample(db):
    student = await mk_user(db, UserRole.STUDENT)
    s = await mk_sample(db, source=Src.STUDENT, owner=student, consent_owner=student)
    return student, s


async def _review(db, sample_id, teacher, scores=A_SCORES, transcript=TEXT):
    await claims.claim_sample(db, teacher=teacher, sample_id=sample_id)
    await svc.save_revision(db, sample_id=sample_id, author=teacher, corrected_transcript=transcript, scores=scores, independent=True)
    return await svc.teacher_submit(db, sample_id=sample_id, teacher=teacher)


async def _rollback(db, *objs):
    """A refused write leaves the session aborted: roll back and reload the ORM objects the test keeps using."""
    await db.rollback()
    for o in objs:
        await db.refresh(o)


async def _fresh(db, sid):
    return await db.get(TrainingSample, sid, populate_existing=True)


async def _no_criteria(db, admin):
    """Scratch DB is shared: revoke whatever criteria earlier tests approved, so THIS test sees the owner's real starting point (none approved)."""
    while (cur := await gold_review.current_config(db)) is not None:
        await gold_review.decide_config(db, admin=admin, version=cur["version"], decision="revoked", reason="test isolation", authorization_ref=None)


async def test_two_distinct_independent_teachers_are_required_and_the_second_reviewer_is_blind(db) -> None:
    admin, t1, t2 = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.TEACHER)
    await gh.ensure_gold_criteria(db, admin)
    _, s = await _student_sample(db)
    sid = s.id
    out = await _review(db, sid, t1)
    assert out.status == S.PENDING_TEACHER_REVIEW
    st = gold_review.public_state(await gold_review.state(db, await _fresh(db, sid)))
    assert st["stage"] == "awaiting_second_review" and st["reviews_done"] == 1
    # the same Teacher can neither claim again nor submit again (service AND database)
    with pytest.raises(DomainError) as e:
        await claims.claim_sample(db, teacher=t1, sample_id=sid)
    assert e.value.code == "already_reviewed"
    db.add(__import__("app.models.training_data", fromlist=["TrainingSampleReview"]).TrainingSampleReview(
        sample_id=sid, stage=__import__("app.models.enums", fromlist=["TrainingReviewStage"]).TrainingReviewStage.TEACHER, decision=Dec.SUBMITTED, reviewer_user_id=t1.id))
    with pytest.raises(DBAPIError):
        await db.commit()
    await _rollback(db, admin, t1, t2)
    # the Admin cannot approve after ONE review, and the database refuses a direct jump to pending_admin
    with pytest.raises(DomainError):
        await svc.admin_decide(db, sample_id=sid, admin=admin, decision=Dec.APPROVED)
    with pytest.raises(DBAPIError):
        await db.execute(text("update training_samples set status = 'pending_admin' where id = :s"), {"s": sid})
        await db.commit()
    await _rollback(db, admin, t1, t2)
    # the second Teacher's view: none of the first reviewer's revisions or scores, AI locked
    await claims.claim_sample(db, teacher=t2, sample_id=sid)
    view = await queries.sample_view(db, await _fresh(db, sid), t2)
    assert view["revisions"] == [] and view["ai_evaluation_locked"] is True and view["gold"]["stage"] == "awaiting_second_review" and view["gold"]["i_reviewed"] is False
    assert "adjudication" not in view["gold"] and "reviews" not in view["gold"]
    await svc.save_revision(db, sample_id=sid, author=t2, corrected_transcript=TEXT, scores=A_SCORES, independent=True)
    done = await svc.teacher_submit(db, sample_id=sid, teacher=t2)
    assert done.status == S.PENDING_ADMIN
    # a Teacher can never approve; the Admin can
    with pytest.raises(DomainError):
        await svc.admin_decide(db, sample_id=sid, admin=t2, decision=Dec.APPROVED)
    assert (await svc.admin_decide(db, sample_id=sid, admin=admin, decision=Dec.APPROVED)).status == S.APPROVED
    av = await gold_review.admin_view(db, await _fresh(db, sid))
    assert av["stage"] == "complete" and av["evaluation"]["outcome"] == "agreement" and {r["reviewer_user_id"] for r in av["reviews"]} == {str(t1.id), str(t2.id)}


async def test_without_approved_criteria_a_reviewed_pair_waits_and_is_never_gold(db) -> None:
    admin, t1, t2 = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.TEACHER)
    await _no_criteria(db, admin)
    student, s = await _student_sample(db)
    sid = s.id
    await _review(db, sid, t1)
    await _review(db, sid, t2)
    smp = await _fresh(db, sid)
    assert smp.status == S.PENDING_TEACHER_REVIEW                         # NOT sent to the Admin
    st = await gold_review.state(db, smp)
    assert st["stage"] == "awaiting_criteria" and st["outcome"] == "criteria_not_approved"
    t3 = await mk_user(db, UserRole.TEACHER)
    assert sid not in {q["sample_id"] for q in await claims.list_queue(db, teacher=t3, limit=100)}   # nobody's work until the owner approves criteria
    with pytest.raises(DomainError) as e:
        await claims.claim_sample(db, teacher=t3, sample_id=sid)
    assert e.value.code == "review_complete"
    res = await ingestion_service.evaluate(db, sample_id=sid, version_id=None)
    assert "two_teacher_gold_review" in res["failed"] and res["eligible"] is False
    # criteria shape is validated; approving needs an Admin AND the owner's authorization reference (service and database)
    with pytest.raises(DomainError):
        await gold_review.propose_config(db, admin=admin, version="bad", criteria={"max_dimension_diff": 1})
    ver = f"r14-{uuid.uuid4().hex[:6]}"
    await gold_review.propose_config(db, admin=admin, version=ver, criteria=gh.WIDE)
    with pytest.raises(DomainError) as e:
        await gold_review.decide_config(db, admin=t1, version=ver, decision="approved", reason="x", authorization_ref="y")
    assert e.value.code == "admin_required"
    with pytest.raises(DomainError) as e:
        await gold_review.decide_config(db, admin=admin, version=ver, decision="approved", reason="x", authorization_ref="")
    assert e.value.code == "authorization_required"
    cid = await db.scalar(text("select id from training_gold_review_configs where version = :v"), {"v": ver})
    with pytest.raises(DBAPIError):
        await db.execute(text("insert into training_gold_config_decisions (config_id, decision, actor_user_id, reason) values (:c, 'approved', :u, 'x')"), {"c": cid, "u": admin.id})
        await db.commit()
    await _rollback(db, admin, t1, t2)
    out = await gold_review.decide_config(db, admin=admin, version=ver, decision="approved", reason="scratch test", authorization_ref="SCRATCH-TEST-ONLY")
    assert out["rejudged"] >= 1
    assert (await _fresh(db, sid)).status == S.PENDING_ADMIN               # the waiting pair is judged with the newly approved criteria


async def test_a_disagreement_needs_a_third_teacher_who_adjudicates_with_a_rationale(db) -> None:
    admin = await mk_user(db, UserRole.ADMIN)
    t1, t2, t3 = [await mk_user(db, UserRole.TEACHER) for _ in range(3)]
    await gh.ensure_gold_criteria(db, admin, {"max_dimension_diff": 2, "max_total_diff": 4, "transcript_rule": "normalized_equal", "consensus_rule": "mean_half_step_down"})
    student, s = await _student_sample(db)
    sid = s.id
    await _review(db, sid, t1, scores=A_SCORES)
    await _review(db, sid, t2, scores=FAR)
    smp = await _fresh(db, sid)
    st = await gold_review.state(db, smp)
    assert smp.status == S.PENDING_TEACHER_REVIEW and st["stage"] == "needs_adjudication" and st["outcome"] == "disagreement"
    assert "content_diff" in st["_evaluation"]["detail"]["reasons"]
    # both original reviews are kept as they were
    revs = (await db.scalars(select(TrainingSampleRevision).where(TrainingSampleRevision.sample_id == sid))).all()
    assert {r.author_user_id for r in revs} == {t1.id, t2.id}
    # the reviewers cannot adjudicate; the queue offers it to a third Teacher as an adjudication slot
    assert sid not in {q["sample_id"] for q in await claims.list_queue(db, teacher=t1, limit=100)}
    slot = {q["sample_id"]: q["gold_slot"] for q in await claims.list_queue(db, teacher=t3, limit=100)}
    assert slot.get(sid) == "adjudication"
    with pytest.raises(DomainError):
        await claims.claim_sample(db, teacher=t2, sample_id=sid)
    await claims.claim_sample(db, teacher=t3, sample_id=sid)
    view = await queries.sample_view(db, await _fresh(db, sid), t3)
    adj = view["gold"]["adjudication"]
    assert [r["reviewer"] for r in adj["reviews"]] == ["A", "B"] and view["ai_evaluation_locked"] is True        # both labels, anonymised; never the AI result
    assert str(t1.id) not in str(view) and str(t2.id) not in str(view)
    with pytest.raises(DomainError):                                       # a rationale is required
        await gold_review.adjudicate(db, sample_id=sid, teacher=t3, final_scores=A_SCORES, final_transcript=TEXT, rationale="  ")
    # the database refuses an adjudication by a reviewer even when the service is bypassed
    ev = st["_evaluation"]["id"]
    with pytest.raises(DBAPIError):
        await db.execute(text("insert into training_sample_adjudications (sample_id, evaluation_id, adjudicator_user_id, final_scores, rationale) values (:s, :e, :u, '{}', 'x')"),
                         {"s": sid, "e": ev, "u": t1.id})
        await db.commit()
    await _rollback(db, admin, t1, t2, t3, student)
    done = await gold_review.adjudicate(db, sample_id=sid, teacher=t3, final_scores=A_SCORES, final_transcript=TEXT, rationale="audio supports reviewer A")
    assert done.status == S.PENDING_ADMIN
    assert (await svc.admin_decide(db, sample_id=sid, admin=admin, decision=Dec.APPROVED)).status == S.APPROVED
    label = await gold_review.final_label(db, await _fresh(db, sid))
    assert label["basis"] == "adjudication" and label["scores"] == dict(sorted(A_SCORES.items()))
    # training is a separate purpose: ingestion also needs the student's own AI-training consent
    await consent_service.withdraw(db, student, consent_service.TRAINING, "test")
    res = await ingestion_service.evaluate(db, sample_id=sid, version_id=None)
    assert "ai_training_consent" in res["failed"] and "two_teacher_gold_review" not in res["failed"]
    await gh.grant_login_training(db, student)
    res = await ingestion_service.evaluate(db, sample_id=sid, version_id=None)
    assert "ai_training_consent" not in res["failed"]


async def test_purposes_are_separate_and_withdrawing_ai_training_blocks_training_use_only(db) -> None:
    admin, t1, t2 = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.TEACHER)
    await gh.ensure_gold_criteria(db, admin)
    student, s = await _student_sample(db)
    sid, rec = s.id, s.source_record_id
    assert (await db.scalar(text("select purpose from training_consents where source_record_id = :r order by seq desc limit 1"), {"r": rec})) == "teacher_review"
    with pytest.raises(DBAPIError):                                        # the per-recording table holds only the Teacher-Review purpose
        await db.execute(text("insert into training_consents (user_id, source_record_type, source_record_id, status, policy_version, policy_text_sha256, purpose) "
                              "select user_id, source_record_type, source_record_id, status, policy_version, policy_text_sha256, 'ai_training' from training_consents where source_record_id = :r limit 1"), {"r": rec})
        await db.commit()
    await _rollback(db, admin, t1, t2, student)
    # an account-level AI-training consent does NOT make a recording appear for review by itself (no Teacher-Review consent = no sample) ...
    other_student = await mk_user(db, UserRole.STUDENT)
    await gh.grant_login_training(db, other_student)
    sub = ch.new_submission(db, other_student)
    await db.commit()
    assert (await db.scalar(select(TrainingSample.id).where(TrainingSample.source_record_id == sub.id))) is None
    # ... and Teacher-Review consent does NOT authorise training
    await _review(db, sid, t1)
    await _review(db, sid, t2)
    await svc.admin_decide(db, sample_id=sid, admin=admin, decision=Dec.APPROVED, reason="ok")
    await consent_service.withdraw(db, student, consent_service.TRAINING, "test")
    assert "ai_training_consent" in (await ingestion_service.evaluate(db, sample_id=sid, version_id=None))["failed"]
    await gh.grant_login_training(db, student)
    ds = await svc.create_dataset(db, admin=admin, name=f"r14-{uuid.uuid4().hex[:6]}", task_type=T.SPEAKING_SCORING)
    v = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    await svc.add_member(db, admin=admin, version_id=v.id, sample_id=sid)
    locked = await svc.lock_version(db, admin=admin, version_id=v.id, seed=7, ratios={"train": 1.0})
    vid = locked.id
    # withdrawing AI training: the Teacher-Review consent stays effective, but the locked version is now flagged and cannot be used for training
    await consent_service.withdraw(db, student, consent_service.TRAINING, "no training please")
    assert await svc.effective_consent_granted(db, rec) is True
    blockers = await svc.version_blockers(db, vid)
    assert [b["reason"] for b in blockers] == ["ai_training_consent_not_effective"]
    with pytest.raises(DomainError) as e:
        await svc.assert_version_trainable(db, vid)
    assert e.value.code == "version_not_trainable"


async def test_adult_verification_needs_a_method_and_evidence_reference_and_is_staff_only_by_default(db, monkeypatch) -> None:
    admin, teacher, student = await mk_user(db, UserRole.ADMIN), await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.STUDENT)
    s = get_settings()
    monkeypatch.setattr(s, "adult_verification_student_accounts_enabled", False)     # the real defaults
    monkeypatch.setattr(s, "adult_verification_allow_synthetic", False)
    for kw, code in (({}, "method_required"), ({"method": "staff_hr_record"}, "evidence_ref_required"), ({"method": "not_a_method", "evidence_ref": "X"}, "method_required"),
                     ({"method": "synthetic_test_only", "evidence_ref": "X"}, "synthetic_not_allowed")):
        with pytest.raises(DomainError) as e:
            await pol.attest_adult(db, admin=admin, user_id=teacher.id, status="adult", basis="test", **kw)
        assert e.value.code == code
    with pytest.raises(DomainError) as e:                                   # owner decision D: Teacher/staff only, even with a real method
        await pol.attest_adult(db, admin=admin, user_id=student.id, status="adult", basis="test", method="signed_declaration_checked", evidence_ref="X")
    assert e.value.code == "staff_only"
    with pytest.raises(DomainError):                                        # only an Admin verifies
        await pol.attest_adult(db, admin=teacher, user_id=teacher.id, status="adult", basis="test", method="synthetic_test_only", evidence_ref="X")
    # the database refuses the same rows even when the service is bypassed (no transaction-local scratch setting)
    for uid, method in ((student.id, "signed_declaration_checked"), (teacher.id, "synthetic_test_only")):
        with pytest.raises(DBAPIError):
            await db.execute(text("insert into training_adult_attestations (user_id, status, basis, set_by, method, evidence_ref) values (:u, 'adult', 'x', :a, :m, 'REF')"),
                             {"u": uid, "a": admin.id, "m": method})
            await db.commit()
        await _rollback(db, admin, teacher, student)
    with pytest.raises(DBAPIError):                                         # `adult` without method/evidence
        await db.execute(text("insert into training_adult_attestations (user_id, status, basis, set_by) values (:u, 'adult', 'x', :a)"), {"u": teacher.id, "a": admin.id})
        await db.commit()
    await _rollback(db, admin, teacher, student)
    # revocation / invalidation is always possible, and the latest row wins
    await pol.attest_adult(db, admin=admin, user_id=student.id, status="unknown", basis="no verification")
    assert await pol.adult_status(db, student.id) == "unknown"
    # in scratch tests only, a SYNTHETIC account can be marked with the synthetic method (clearly labelled as such)
    monkeypatch.setattr(s, "adult_verification_allow_synthetic", True)
    row = await pol.attest_adult(db, admin=admin, user_id=teacher.id, status="adult", basis="scratch", method="synthetic_test_only", evidence_ref="SCRATCH-TEST")
    assert row.method == "synthetic_test_only" and await pol.adult_status(db, teacher.id) == "adult"
    await pol.attest_adult(db, admin=admin, user_id=teacher.id, status="minor", basis="revoked in test")
    assert await pol.adult_status(db, teacher.id) == "minor"
    assert any(r["method"] == "synthetic_test_only" for r in await pol.list_attestations(db, limit=500))
