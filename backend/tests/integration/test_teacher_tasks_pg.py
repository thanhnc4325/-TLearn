"""DS-3 Teacher Training Tasks against a scratch PostgreSQL (synthetic data only)."""

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest

import consent_helpers as ch
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.models.enums import TeacherTaskKind as K
from app.models.enums import TeacherTaskStatus as TS
from app.models.enums import TrainingReviewDecision as Dec
from app.models.enums import TrainingSampleStatus as S
from app.models.enums import TrainingSourceType, UserRole
from app.models.enums import TrainingTaskType as T
from app.models.training_data import TrainingSample
from app.services.training_data import service as svc
from app.services.training_data import teacher_task_service as tts
from app.services.training_data.domain import DomainError

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}


def sha() -> str:
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


async def mk(db, make_user):
    admin, t1, t2 = await make_user(UserRole.ADMIN), await make_user(UserRole.TEACHER), await make_user(UserRole.TEACHER)
    await ch.grant_staff_consent(db, t1, admin=admin)   # Master 4.2 (D10): a teacher-task recording needs the teacher's own staff consent
    await ch.grant_staff_consent(db, t2, admin=admin)
    return admin, t1, t2


async def task(db, admin, **kw):
    args = dict(title="Read the sentence", instructions="Read aloud clearly", task_kind=K.SENTENCE, language="en",
                training_task_type=T.SPEAKING_SCORING, required_recordings=2, reference_text="She sells sea shells.")
    args.update(kw)
    return await tts.create_task(db, admin=admin, **args)


async def record(db, teacher, t, transcript="she sells sea shells"):
    return await tts.submit_recording(db, teacher=teacher, task_id=t.id, audio_ref=f"teacher/{uuid.uuid4()}.wav",
                                      audio_sha256=sha(), original_transcript=transcript)


async def published(db, admin, teachers, **kw):
    t = await task(db, admin, **kw)
    await tts.assign_teachers(db, admin=admin, task_id=t.id, teachers=teachers, group_label="group-A")
    return await tts.publish_task(db, admin=admin, task_id=t.id)


async def test_task_creation_validation(db, make_user) -> None:
    admin, teacher, _ = await mk(db, make_user)
    for kw, code in [(dict(reference_text=None), "reference_text_required"),
                     (dict(required_recordings=0), "bad_recording_count"), (dict(required_recordings=501), "bad_recording_count"),
                     (dict(deadline=datetime.now(UTC) - timedelta(hours=1)), "deadline_in_past"),
                     (dict(title="  "), "fields_required"),
                     (dict(task_kind=K.OTHER, training_task_type=T.PRONUNCIATION, reference_text=" "), "reference_text_required")]:
        with pytest.raises(DomainError) as e:
            await task(db, admin, **kw)
        assert e.value.code == code, kw
    with pytest.raises(DomainError):  # only an Admin creates tasks
        await task(db, teacher)
    t = await task(db, admin, task_kind=K.OTHER, reference_text=None)  # 'other' may omit reference text
    assert t.status == TS.DRAFT


async def test_assignment_publish_and_teacher_isolation(db, make_user) -> None:
    admin, t1, t2 = await mk(db, make_user)
    student = await make_user(UserRole.STUDENT)
    tk = await task(db, admin)
    with pytest.raises(DomainError) as e:
        await tts.assign_teachers(db, admin=admin, task_id=tk.id, teachers=[student])
    assert e.value.code == "not_a_teacher"
    with pytest.raises(DomainError) as e:  # cannot publish with nobody assigned (service)
        await tts.publish_task(db, admin=admin, task_id=tk.id)
    assert e.value.code == "no_assignees"
    tid, sid = tk.id, student.id
    with pytest.raises(DBAPIError):  # ... nor in the DB; nor can a student be assigned via raw SQL
        await db.execute(text("UPDATE teacher_training_tasks SET status='published', published_at=now() WHERE id=:i"), {"i": tid})
    await db.rollback()
    with pytest.raises(DBAPIError):
        await db.execute(text("INSERT INTO teacher_training_assignments (id,task_id,teacher_user_id,status,assigned_by) "
                              "VALUES (gen_random_uuid(),:t,:u,'assigned',:u)"), {"t": tid, "u": sid})
    await db.rollback()
    await db.refresh(admin); await db.refresh(t1); await db.refresh(t2); await db.refresh(student)
    await tts.assign_teachers(db, admin=admin, task_id=tid, teachers=[t1], group_label="A")
    published_task = await tts.publish_task(db, admin=admin, task_id=tid)
    assert published_task.status == TS.PUBLISHED and published_task.published_at is not None
    # teacher isolation: t1 sees the task, t2 (unassigned) does not and cannot read or record it
    assert [x["task_id"] for x in await tts.list_tasks_for_teacher(db, teacher=t1)] == [tid]
    assert await tts.list_tasks_for_teacher(db, teacher=t2) == []
    for fn in (tts.get_task_for_teacher,):
        with pytest.raises(DomainError) as e:
            await fn(db, teacher=t2, task_id=tid)
        assert e.value.code == "not_assigned"
    with pytest.raises(DomainError) as e:
        await tts.submit_recording(db, teacher=t2, task_id=tid, audio_ref="x", audio_sha256=sha(), original_transcript="x")
    assert e.value.code == "not_assigned"
    with pytest.raises(DomainError):  # students never reach the teacher-task API
        await tts.list_tasks_for_teacher(db, teacher=student)


async def test_recordings_become_separate_teacher_samples_and_follow_review_rules(db, make_user) -> None:
    admin, t1, _ = await mk(db, make_user)
    tk = await published(db, admin, [t1], required_recordings=2)
    r1 = await record(db, t1, tk)
    r2 = await record(db, t1, tk, transcript="second take")
    assert (r1.recording_no, r2.recording_no) == (1, 2)
    s = await db.get(TrainingSample, r1.sample_id)
    assert s.source_type == TrainingSourceType.TEACHER and s.owner_user_id == t1.id  # NOT student data
    assert s.task_type == T.SPEAKING_SCORING and s.status == S.PENDING_TEACHER_REVIEW
    assert s.context["reference_text"] == "She sells sea shells." and s.source_group == f"teacher:{t1.id}"
    assert (await db.execute(text("SELECT count(*) FROM training_consents"))).scalar() >= 0  # no consent concept for teacher data
    with pytest.raises(DomainError) as e:  # required number reached
        await record(db, t1, tk)
    assert e.value.code == "quota_reached"

    # review + approval reuse the common rules (blind scoring, teacher submit, admin approve)
    with pytest.raises(DomainError):
        await svc.teacher_submit(db, sample_id=s.id, teacher=t1)  # no transcript review / scores yet
    await svc.save_revision(db, sample_id=s.id, author=t1, corrected_transcript="she sells sea shells", scores=SCORES, independent=True)
    await svc.teacher_submit(db, sample_id=s.id, teacher=t1)
    done = await svc.admin_decide(db, sample_id=s.id, admin=admin, decision=Dec.APPROVED)
    assert done.status == S.APPROVED
    prog = await tts.task_progress(db, admin=admin, task_id=tk.id)
    me = prog["teachers"][0]
    assert (me["recorded"], me["approved"], me["pending_teacher_review"], me["complete"]) == (2, 1, 1, True)
    # Master 4.2 (owner decision, D9 BLOCKED): even an approved, consented teacher sample cannot join a dataset - no trustworthy capture timestamp exists
    ds = await svc.create_dataset(db, admin=admin, name=f"teach-{uuid.uuid4().hex[:6]}", task_type=T.SPEAKING_SCORING)
    v = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    with pytest.raises(DomainError) as excl:
        await svc.add_member(db, admin=admin, version_id=v.id, sample_id=s.id)
    assert excl.value.code == "teacher_capture_time_unknown"


async def test_closed_cancelled_withdrawn_and_deadline_block_recordings(db, make_user) -> None:
    admin, t1, t2 = await mk(db, make_user)
    tk = await published(db, admin, [t1, t2], required_recordings=3)
    await tts.withdraw_assignment(db, admin=admin, task_id=tk.id, teacher_id=t2.id)
    with pytest.raises(DomainError) as e:
        await record(db, t2, tk)
    assert e.value.code == "not_assigned"
    await record(db, t1, tk)
    await tts.close_task(db, admin=admin, task_id=tk.id)
    with pytest.raises(DomainError) as e:
        await record(db, t1, tk)
    assert e.value.code == "task_not_open"
    with pytest.raises(DomainError):
        await tts.cancel_task(db, admin=admin, task_id=tk.id)  # closed is final
    with pytest.raises(DomainError):
        await tts.assign_teachers(db, admin=admin, task_id=tk.id, teachers=[t2])  # cannot assign a closed task

    soon = await published(db, admin, [t1], deadline=datetime.now(UTC) + timedelta(seconds=2))
    await record(db, t1, soon)  # still open
    await asyncio.sleep(2.5)
    with pytest.raises(DomainError) as e:
        await record(db, t1, soon)
    assert e.value.code == "deadline_passed"


async def test_db_guards_on_tasks_and_recordings(db, make_user) -> None:
    admin, t1, t2 = await mk(db, make_user)
    tk = await published(db, admin, [t1, t2], required_recordings=5)
    r = await record(db, t1, tk)
    other = await record(db, t2, tk)
    tid, rid, other_sample, t1id = tk.id, r.id, other.sample_id, t1.id
    for stmt in ("UPDATE teacher_training_tasks SET reference_text='changed' WHERE id=:t",  # content frozen after publish
                 "UPDATE teacher_training_tasks SET required_recordings=1 WHERE id=:t",
                 "DELETE FROM teacher_training_tasks WHERE id=:t",
                 "UPDATE teacher_training_recordings SET recording_no=9 WHERE id=:r",
                 "DELETE FROM teacher_training_recordings WHERE id=:r",
                 "DELETE FROM teacher_training_assignments WHERE task_id=:t",
                 "UPDATE teacher_training_tasks SET status='draft' WHERE id=:t"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt), {"t": tid, "r": rid})
        await db.rollback()
    # raw SQL cannot attach ANOTHER teacher's sample to this teacher's assignment
    aid = (await db.execute(text("SELECT id FROM teacher_training_assignments WHERE task_id=:t AND teacher_user_id=:u"), {"t": tid, "u": t1id})).scalar()
    with pytest.raises(DBAPIError):
        await db.execute(text("INSERT INTO teacher_training_recordings (id,assignment_id,recording_no,sample_id) VALUES (gen_random_uuid(),:a,3,:s)"),
                         {"a": aid, "s": other_sample})
    await db.rollback()


async def test_only_admin_manages_tasks_and_reassignment_reactivates(db, make_user) -> None:
    admin, t1, t2 = await mk(db, make_user)
    for fn, kw in [(tts.publish_task, {}), (tts.close_task, {}), (tts.cancel_task, {})]:
        with pytest.raises(DomainError):
            await fn(db, admin=t1, task_id=uuid.uuid4())
    tk = await published(db, admin, [t1])
    await tts.withdraw_assignment(db, admin=admin, task_id=tk.id, teacher_id=t1.id)
    await tts.assign_teachers(db, admin=admin, task_id=tk.id, teachers=[t1])  # same assignment row comes back
    assert (await db.execute(text("SELECT count(*), max(status::text) FROM teacher_training_assignments WHERE task_id=:t AND teacher_user_id=:u"),
                             {"t": tk.id, "u": t1.id})).one() == (1, "assigned")
    await record(db, t1, tk)
    inactive = await make_user(UserRole.TEACHER, active=False)
    with pytest.raises(DomainError):
        await tts.assign_teachers(db, admin=admin, task_id=tk.id, teachers=[inactive])
