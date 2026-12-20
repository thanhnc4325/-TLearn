"""DS-1 training-data core against a REAL scratch PostgreSQL (ORM + migrations + triggers).

SKIPPED unless TLEARN_SCRATCH_DB_TEST=1 and DATABASE_URL contains 'scratch' (it COMMITS rows; the
append-only/immutability triggers forbid deleting them). Never point it at the live database.
See tests/integration/test_registry_pg.py for the container recipe; migrate to head first.
"""

import hashlib
import os
import uuid

import pytest

import consent_helpers as ch
import gold_helpers as gh
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.enums import TrainingConsentStatus
from app.models.enums import (
    TrainingReviewDecision as Dec,
)
from app.models.enums import TrainingSampleStatus as S
from app.models.enums import TrainingSourceType as Src
from app.models.enums import TrainingTaskType as T
from app.models.enums import UserRole
from app.models.training_data import (
    TrainingAiReveal,
    TrainingBenchmarkExclusion,
    TrainingSample,
    TrainingSampleRevision,
)
from app.models.user import User
from app.services.training_data import claims
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError

pytestmark = pytest.mark.skipif(
    os.environ.get("TLEARN_SCRATCH_DB_TEST") != "1", reason="scratch-DB test (see module docstring)"
)

SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}
AI = {"overall_score": 75.5, "model": "baseline"}


@pytest.fixture
async def db():
    settings = get_settings()
    assert settings.database_url and "scratch" in settings.database_url, "scratch DB only"
    engine = create_async_engine(settings.sqlalchemy_database_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


async def mk_user(db: AsyncSession, role: UserRole, *, labeling: bool = True) -> User:
    u = User(email=f"{role.value}-{uuid.uuid4().hex[:8]}@example.com", hashed_password=hash_password("pw-scratch-1"),
             full_name=role.value, role=role)
    db.add(u)
    await db.commit()
    if labeling and role == UserRole.TEACHER:   # E2E (2026-12-09): Teacher participation consent through the real service
        import consent_helpers

        await consent_helpers.grant_labeling(db, u)
    return u


def sha() -> str:
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


async def mk_sample(db, *, source=Src.TEACHER, task=T.SPEAKING_SCORING, owner=None, group=None, consent_owner=None,
                    rec_id=None, transcript="hello there my friend", context=None):
    rec_id = rec_id or uuid.uuid4()
    if source == Src.STUDENT:
        # Master 4.2: a REAL recording, an approved policy, an attested adult and a consent given through the same trigger path as production
        admin0 = await ch.make_admin(db)
        p = await ch.ensure_policy(db, admin0)            # the policy must be approved BEFORE the recording exists (D9)
        await ch.ensure_adult(db, admin0, consent_owner)
        ch.new_submission(db, consent_owner, sid=rec_id)
        await db.commit()
        await svc.record_consent(db, user=consent_owner, submission_id=rec_id, status=TrainingConsentStatus.GRANTED,
                                 policy_version=p.version, policy_text_sha256=p.text_sha256, owner_id=consent_owner.id)
    if source == Src.TEACHER:
        owner = owner or await mk_user(db, UserRole.TEACHER)
        await ch.grant_staff_consent(db, owner)
    sample = await svc.create_sample(
        db, source_type=source, task_type=task, source_record_id=rec_id,
        owner_user_id=owner.id if owner else None, source_group=group or f"g-{uuid.uuid4().hex[:8]}",
        language="en", audio_ref=f"uploads/{rec_id}.wav", audio_sha256=sha(), original_transcript=transcript,
        ai_evaluation=AI, context=context,
    )
    return sample


async def review_and_approve(db, sample, teacher, admin, *, scores=True, independent=True):
    if sample.source_type == Src.STUDENT:  # WP-B1.1: edits on a student sample need a live claim (real claim flow)
        await claims.claim_sample(db, teacher=teacher, sample_id=sample.id)
    await svc.save_revision(db, sample_id=sample.id, author=teacher, corrected_transcript="hello there my friend",
                            scores=SCORES if scores else None, independent=independent)
    await svc.teacher_submit(db, sample_id=sample.id, teacher=teacher)
    if sample.source_type == Src.STUDENT:   # Round 14 (decision B): a second, different Teacher reviews independently
        await gh.second_review(db, sample.id, await mk_user(db, UserRole.TEACHER), admin=admin, scores=SCORES if scores else None, with_scores=scores)
        await gh.grant_login_training(db, await db.get(User, sample.owner_user_id))
    return await svc.admin_decide(db, sample_id=sample.id, admin=admin, decision=Dec.APPROVED)


async def raises_db(db, coro):
    with pytest.raises((DBAPIError, DomainError)):
        await coro
    await db.rollback()


# ---------------------------------------------------------------------------------------------------


async def test_student_without_consent_cannot_enter_service_or_db(db) -> None:
    student = await mk_user(db, UserRole.STUDENT)
    rec = uuid.uuid4()  # a "historical" recording: no consent was ever recorded for it
    with pytest.raises(DomainError) as e:
        await svc.create_sample(db, source_type=Src.STUDENT, task_type=T.SPEAKING_SCORING, source_record_id=rec,
                                owner_user_id=student.id, source_group="g", language="en", audio_ref="x",
                                audio_sha256=sha())
    assert e.value.code == "consent_required"
    # bypass the service: the DB trigger still refuses
    db.add(TrainingSample(source_type=Src.STUDENT, task_type=T.SPEAKING_SCORING, source_record_id=rec,
                          owner_user_id=student.id, source_group="g", language="en", audio_ref="x",
                          audio_sha256=sha(), original_sha256=sha(), status=S.PENDING_TEACHER_REVIEW))
    with pytest.raises(DBAPIError):
        await db.commit()
    await db.rollback()


async def test_only_the_owner_can_consent(db) -> None:
    owner, other = await mk_user(db, UserRole.STUDENT), await mk_user(db, UserRole.STUDENT)
    with pytest.raises(DomainError):
        await svc.record_consent(db, user=other, submission_id=uuid.uuid4(), status=TrainingConsentStatus.GRANTED, policy_version="v1",
                                 policy_text_sha256="0" * 64, owner_id=owner.id)


async def test_student_flow_blind_scoring_and_approval(db) -> None:
    student = await mk_user(db, UserRole.STUDENT)
    teacher = await mk_user(db, UserRole.TEACHER)
    admin = await mk_user(db, UserRole.ADMIN)
    s = await mk_sample(db, source=Src.STUDENT, owner=student, consent_owner=student)
    assert s.status == S.PENDING_TEACHER_REVIEW
    await claims.claim_sample(db, teacher=teacher, sample_id=s.id)  # WP-B1.1: a student sample is edited under a live claim

    # AI result is locked until the teacher's independent complete scores exist
    with pytest.raises(DomainError) as e:
        await svc.reveal_ai_result(db, sample_id=s.id, user=teacher)
    assert e.value.code == "blind_scoring_required"
    # ... and the DB refuses a reveal row too
    db.add(TrainingAiReveal(sample_id=s.id, user_id=teacher.id))
    with pytest.raises(DBAPIError):
        await db.commit()
    await db.rollback()
    await db.refresh(teacher); await db.refresh(s); await db.refresh(admin)

    # cannot submit without independent scores
    await svc.save_revision(db, sample_id=s.id, author=teacher, corrected_transcript="hello there my friend")
    with pytest.raises(DomainError) as e:
        await svc.teacher_submit(db, sample_id=s.id, teacher=teacher)
    assert e.value.code == "independent_scores_required"

    await svc.save_revision(db, sample_id=s.id, author=teacher, corrected_transcript=None, scores=SCORES, independent=True)
    assert (await svc.reveal_ai_result(db, sample_id=s.id, user=teacher)) == AI

    # after the reveal an "independent" claim is refused by the DB (service bypassed)
    db.add(TrainingSampleRevision(sample_id=s.id, revision_no=99, author_user_id=teacher.id, independent=True))
    with pytest.raises(DBAPIError):
        await db.commit()
    await db.rollback()
    await db.refresh(teacher); await db.refresh(s); await db.refresh(admin)

    # admin cannot approve before the teacher submitted
    with pytest.raises(DomainError):
        await svc.admin_decide(db, sample_id=s.id, admin=admin, decision=Dec.APPROVED)
    await svc.teacher_submit(db, sample_id=s.id, teacher=teacher)
    # Round 14 (decision B): ONE review is not enough for the Admin
    with pytest.raises(DomainError):
        await svc.admin_decide(db, sample_id=s.id, admin=admin, decision=Dec.APPROVED)
    await gh.second_review(db, s.id, await mk_user(db, UserRole.TEACHER), admin=admin, scores=SCORES)
    out = await svc.admin_decide(db, sample_id=s.id, admin=admin, decision=Dec.APPROVED)
    assert out.status == S.APPROVED


async def test_non_admin_cannot_approve_and_reject_needs_reason(db) -> None:
    teacher, admin = await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.ADMIN)
    s = await mk_sample(db, owner=teacher)
    await svc.save_revision(db, sample_id=s.id, author=teacher, corrected_transcript="t", scores=SCORES, independent=True)
    await svc.teacher_submit(db, sample_id=s.id, teacher=teacher)
    with pytest.raises(DomainError):
        await svc.admin_decide(db, sample_id=s.id, admin=teacher, decision=Dec.APPROVED)
    with pytest.raises(DomainError) as e:
        await svc.admin_decide(db, sample_id=s.id, admin=admin, decision=Dec.REJECTED, reason="")
    assert e.value.code == "reason_required"


async def test_originals_immutable_and_samples_not_deletable(db) -> None:
    teacher = await mk_user(db, UserRole.TEACHER)
    s = await mk_sample(db, owner=teacher)
    sid = s.id
    for stmt in ("UPDATE training_samples SET original_transcript='tampered' WHERE id=:i",
                 "UPDATE training_samples SET ai_evaluation='{}'::jsonb WHERE id=:i",
                 "UPDATE training_samples SET status='approved' WHERE id=:i",  # skips the review states
                 "DELETE FROM training_samples WHERE id=:i"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt), {"i": sid})
        await db.rollback()


async def test_append_only_history_tables(db) -> None:
    teacher = await mk_user(db, UserRole.TEACHER)
    student = await mk_user(db, UserRole.STUDENT)
    await mk_sample(db, source=Src.STUDENT, owner=student, consent_owner=student)  # ensures a consent row exists
    s = await mk_sample(db, owner=teacher)
    sid = s.id
    await svc.save_revision(db, sample_id=sid, author=teacher, corrected_transcript="x", scores=SCORES)
    await svc.add_annotation(db, sample_id=sid, author=teacher, kind="ai_wrong", payload={"dimension": "grammar"})
    for stmt in ("UPDATE training_sample_revisions SET comment='x' WHERE sample_id=:i",
                 "DELETE FROM training_sample_revisions WHERE sample_id=:i",
                 "UPDATE training_sample_scores SET score=1 WHERE revision_id IN (SELECT id FROM training_sample_revisions WHERE sample_id=:i)",
                 "DELETE FROM training_sample_annotations WHERE sample_id=:i",
                 "UPDATE training_consents SET status='granted'"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt), {"i": sid})
        await db.rollback()


async def test_scores_validate_rubric_steps(db) -> None:
    teacher = await mk_user(db, UserRole.TEACHER)
    s = await mk_sample(db, owner=teacher)
    for bad in ({**SCORES, "content": 41.0}, {**SCORES, "grammar": 20.3}, {"content": 10.0}):
        with pytest.raises(Exception):
            await svc.save_revision(db, sample_id=s.id, author=teacher, corrected_transcript="x", scores=bad)
        await db.rollback()


async def test_dataset_flow_three_sources_lock_and_reproducible_hash(db) -> None:
    student = await mk_user(db, UserRole.STUDENT)
    teacher = await mk_user(db, UserRole.TEACHER)
    admin = await mk_user(db, UserRole.ADMIN)
    name = f"asr-{uuid.uuid4().hex[:6]}"
    ds = await svc.create_dataset(db, admin=admin, name=name, task_type=T.ASR)
    v1 = await svc.create_version(db, admin=admin, dataset_id=ds.id)

    stu = await mk_sample(db, source=Src.STUDENT, task=T.ASR, owner=student, consent_owner=student)
    tea = await mk_sample(db, source=Src.TEACHER, task=T.ASR, owner=teacher)
    ext = await mk_sample(db, source=Src.EXTERNAL, task=T.ASR)  # external: pending_admin, no teacher stage
    assert ext.status == S.PENDING_ADMIN

    # not approved yet -> cannot join (service and DB)
    with pytest.raises(DomainError) as e:
        await svc.add_member(db, admin=admin, version_id=v1.id, sample_id=stu.id)
    assert e.value.code == "sample_not_approved"

    await claims.claim_sample(db, teacher=teacher, sample_id=stu.id)  # WP-B1.1: student sample edited under a live claim
    for smp in (stu, tea):
        await svc.save_revision(db, sample_id=smp.id, author=teacher, corrected_transcript="hello there my friend")
        await svc.teacher_submit(db, sample_id=smp.id, teacher=teacher)
        if smp is stu:   # Round 14 (decision B): student data needs a second, different Teacher
            await gh.second_review(db, smp.id, await mk_user(db, UserRole.TEACHER), admin=admin, with_scores=False)
        await svc.admin_decide(db, sample_id=smp.id, admin=admin, decision=Dec.APPROVED)
    await gh.grant_login_training(db, student)   # training is a separate purpose (the student's own AI-training consent)
    await svc.admin_decide(db, sample_id=ext.id, admin=admin, decision=Dec.APPROVED)  # external: admin only

    with pytest.raises(DomainError) as excl:   # Master 4.2 (owner decision, D9 BLOCKED): teacher recordings are excluded from training (no trustworthy capture timestamp)
        await svc.add_member(db, admin=admin, version_id=v1.id, sample_id=tea.id)
    assert excl.value.code == "teacher_capture_time_unknown"
    for smp in (stu, ext):
        await svc.add_member(db, admin=admin, version_id=v1.id, sample_id=smp.id)

    locked = await svc.lock_version(db, admin=admin, version_id=v1.id, seed=42, ratios={"train": 1.0})
    assert locked.status.value == "locked" and locked.member_count == 2 and len(locked.content_sha256) == 64

    # same members + same seed in a second version -> identical content hash (reproducible)
    v2 = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    for smp in (stu, ext):
        await svc.add_member(db, admin=admin, version_id=v2.id, sample_id=smp.id)
    locked2 = await svc.lock_version(db, admin=admin, version_id=v2.id, seed=42, ratios={"train": 1.0})
    assert locked2.content_sha256 == locked.content_sha256 and locked2.version_no == 2

    # a locked version is immutable
    vid, tea_id = v1.id, tea.id
    for stmt in ("UPDATE training_dataset_versions SET seed=1 WHERE id=:i",
                 "DELETE FROM training_dataset_versions WHERE id=:i",
                 "DELETE FROM training_dataset_members WHERE version_id=:i",
                 "UPDATE training_dataset_members SET split='test' WHERE version_id=:i"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt), {"i": vid})
        await db.rollback()
    await db.refresh(admin)
    with pytest.raises(DomainError) as e:
        await svc.add_member(db, admin=admin, version_id=vid, sample_id=tea_id)
    assert e.value.code == "version_not_draft"


async def test_task_compatibility_is_per_task(db) -> None:
    teacher, admin = await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.ADMIN)
    ds = await svc.create_dataset(db, admin=admin, name=f"sc-{uuid.uuid4().hex[:6]}", task_type=T.SPEAKING_SCORING)
    v = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    asr_only = await mk_sample(db, task=T.ASR, owner=teacher)
    await review_and_approve(db, asr_only, teacher, admin, scores=False, independent=False)
    with pytest.raises(DomainError) as e:  # approved for ASR != valid for speaking scoring
        await svc.add_member(db, admin=admin, version_id=v.id, sample_id=asr_only.id)
    assert e.value.code == "task_mismatch"
    # a speaking_scoring external sample WITHOUT reference scores cannot even be approved
    ext = await mk_sample(db, source=Src.EXTERNAL, task=T.SPEAKING_SCORING)
    with pytest.raises(DomainError) as e:
        await svc.admin_decide(db, sample_id=ext.id, admin=admin, decision=Dec.APPROVED)
    assert e.value.code == "incompatible_with_task"
    # pronunciation without labels cannot be approved either
    pr = await mk_sample(db, task=T.PRONUNCIATION, owner=teacher)
    await svc.save_revision(db, sample_id=pr.id, author=teacher, corrected_transcript="x")
    await svc.teacher_submit(db, sample_id=pr.id, teacher=teacher)
    with pytest.raises(DomainError) as e:
        await svc.admin_decide(db, sample_id=pr.id, admin=admin, decision=Dec.APPROVED)
    assert e.value.code == "incompatible_with_task"


async def test_leakage_guard_blocks_excluded_sample_group_and_hash(db) -> None:
    teacher, admin = await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.ADMIN)
    ds = await svc.create_dataset(db, admin=admin, name=f"lk-{uuid.uuid4().hex[:6]}", task_type=T.ASR)
    v = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    group = f"bench-{uuid.uuid4().hex[:8]}"
    s = await mk_sample(db, task=T.ASR, owner=teacher, group=group)
    await review_and_approve(db, s, teacher, admin, scores=False, independent=False)
    db.add(TrainingBenchmarkExclusion(kind="source_group", value=group, reason="official benchmark", created_by=admin.id))
    await db.commit()
    with pytest.raises(DomainError) as e:
        await svc.add_member(db, admin=admin, version_id=v.id, sample_id=s.id)
    assert e.value.code == "benchmark_leakage"
    # bypassing the service: the DB trigger refuses the member row too
    from app.models.training_data import TrainingDatasetMember
    db.add(TrainingDatasetMember(version_id=v.id, sample_id=s.id, audio_sha256=s.audio_sha256,
                                 source_group=s.source_group, source_type=s.source_type))
    with pytest.raises(DBAPIError):
        await db.commit()
    await db.rollback()


async def test_withdrawal_excludes_future_versions_and_flags_locked_ones(db) -> None:
    student = await mk_user(db, UserRole.STUDENT)
    teacher = await mk_user(db, UserRole.TEACHER)
    admin = await mk_user(db, UserRole.ADMIN)
    ds = await svc.create_dataset(db, admin=admin, name=f"wd-{uuid.uuid4().hex[:6]}", task_type=T.ASR)
    v1 = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    rec = uuid.uuid4()
    s = await mk_sample(db, source=Src.STUDENT, task=T.ASR, owner=student, consent_owner=student, rec_id=rec)
    await review_and_approve(db, s, teacher, admin, scores=False, independent=False)
    await svc.add_member(db, admin=admin, version_id=v1.id, sample_id=s.id)
    locked = await svc.lock_version(db, admin=admin, version_id=v1.id, seed=1, ratios={"train": 1.0})
    sid, vid1 = s.id, locked.id

    await ch.withdraw_consent(db, student, rec)
    refreshed = await db.get(TrainingSample, sid, populate_existing=True)
    assert refreshed.status == S.WITHDRAWN
    assert vid1 in await svc.versions_containing_withdrawn(db)  # locked version untouched, but flagged
    v2 = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    with pytest.raises(DomainError):  # not approved any more -> cannot join a new version
        await svc.add_member(db, admin=admin, version_id=v2.id, sample_id=sid)


async def test_empty_version_and_missing_split_data_cannot_lock(db) -> None:
    teacher, admin = await mk_user(db, UserRole.TEACHER), await mk_user(db, UserRole.ADMIN)
    ds = await svc.create_dataset(db, admin=admin, name=f"em-{uuid.uuid4().hex[:6]}", task_type=T.ASR)
    v = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    with pytest.raises(DomainError) as e:
        await svc.lock_version(db, admin=admin, version_id=v.id, seed=1)
    assert e.value.code == "empty_version"
    s = await mk_sample(db, source=Src.EXTERNAL, task=T.ASR)   # Master 4.2: a teacher recording cannot be a member (D9 blocked); an external sample is approved by the Admin only
    await svc.admin_decide(db, sample_id=s.id, admin=admin, decision=Dec.APPROVED)
    await svc.add_member(db, admin=admin, version_id=v.id, sample_id=s.id)
    with pytest.raises(DomainError) as e:  # default 80/10/10 with a single group -> val/test empty
        await svc.lock_version(db, admin=admin, version_id=v.id, seed=1)
    assert e.value.code == "insufficient_data"
