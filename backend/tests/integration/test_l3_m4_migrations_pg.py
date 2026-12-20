"""PostgreSQL behaviour of migrations l3h8d0f2a4c6 (run kinds) and m4i9e1g3b5d7 (student shares). WRITTEN, NEVER EXECUTED: it needs a database that is at head m4i9e1g3b5d7,
which requires an approved migration run (gate G1). Skipped unless TLEARN_SCRATCH_DB_TEST=1 AND TLEARN_L3_M4_APPLIED=1.

Safety: every statement runs inside ONE outer transaction that is ALWAYS rolled back (negative cases use SAVEPOINTs), so no row survives; tl_app has no DELETE and the
tables forbid it anyway, which is why cleanup is by rollback. Data is borrowed from the scratch database (a free-topic submission, its owner, a teacher), never created.
"""
import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

pytestmark = pytest.mark.skipif(
    os.environ.get("TLEARN_SCRATCH_DB_TEST") != "1" or os.environ.get("TLEARN_L3_M4_APPLIED") != "1", reason="needs a database migrated to m4i9e1g3b5d7 (gate G1)"
)

H64 = "a" * 64
# `ck_speaking_evaluation_runs_completed_audit` (i0e5) requires the actual model + prompt/schema hashes + completed_at on a completed row
INSERT_RUN = ("insert into speaking_evaluation_runs (id, submission_id, user_id, run_kind, correlation_id, status, evaluation, prompt_profile, prompt_hash, schema_hash, "
              "actual_model_ref, completed_at) values (:id, :sid, :uid, :kind, :cid, cast(:st as varchar), cast(:ev as jsonb), 'p', '" + H64 + "', '" + H64 + "', "
              "case when cast(:st as varchar) = 'completed' then 'qwen3:8b' end, case when cast(:st as varchar) = 'completed' then now() end)")
INSERT_SHARE = "insert into speaking_submission_shares (id, submission_id, student_id, teacher_id, expires_at) values (:id, :sid, :st, :t, now() + interval '7 days')"


@pytest.fixture
async def ctx():
    # a per-test engine without pooling: the global engine of app.db.session is bound to the first test's event loop
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    async with AsyncSession(engine, expire_on_commit=False) as db:
        free = (await db.execute(text("select id, user_id from speaking_submissions where lesson_id is null limit 1"))).first()
        course_bound = (await db.execute(text("select id, user_id from speaking_submissions where lesson_id is not null limit 1"))).first()
        teacher = (await db.execute(text("select id from users where role::text='teacher' and is_active limit 1"))).scalar()
        other_teacher = (await db.execute(text("select id from users where role::text='teacher' and is_active and id <> :t limit 1"), {"t": teacher})).scalar()
        inactive_teacher = (await db.execute(text("select id from users where role::text='teacher' and not is_active limit 1"))).scalar()
        if free is None or teacher is None:
            pytest.skip("scratch data has no free-topic submission or teacher")
        try:
            yield db, SimpleCtx(free, course_bound, teacher, other_teacher, inactive_teacher)
        finally:
            await db.rollback()
    await engine.dispose()


class SimpleCtx:
    def __init__(self, free, course_bound, teacher, other_teacher, inactive_teacher):
        self.sub, self.student = free
        self.course_bound = course_bound
        self.teacher, self.other_teacher, self.inactive_teacher = teacher, other_teacher, inactive_teacher


async def refused(db, sql, params):
    """True when the statement is rejected by a constraint/trigger (inside a savepoint, so the outer transaction survives)."""
    sp = await db.begin_nested()
    try:
        await db.execute(text(sql), params)
    except DBAPIError:
        await sp.rollback()
        return True
    await sp.rollback()
    return False


async def test_schema_is_at_the_new_head_with_the_new_objects(ctx):
    db, _ = ctx
    # (tl_app has no privilege on alembic_version by policy; the head itself is verified by the migrator in the migration evidence)
    cols = {r[0] for r in (await db.execute(text("select column_name from information_schema.columns where table_name='speaking_evaluation_runs'"))).all()}
    assert {"run_kind", "evaluation", "correlation_id", "serving_contract_hash", "quota_charged", "quota_refunded"} <= cols
    assert (await db.execute(text("select to_regclass('public.speaking_submission_shares') is not null"))).scalar() is True


async def test_share_guard_owner_only_free_topic_only_active_teacher_only(ctx):
    db, c = ctx
    sid = str(uuid.uuid4())
    assert await refused(db, INSERT_SHARE, {"id": sid, "sid": c.sub, "st": c.teacher, "t": c.teacher}) is True            # student == teacher / not the owner
    assert await refused(db, INSERT_SHARE, {"id": sid, "sid": c.sub, "st": c.student, "t": c.student}) is True            # target is not a teacher
    if c.inactive_teacher:
        assert await refused(db, INSERT_SHARE, {"id": sid, "sid": c.sub, "st": c.student, "t": c.inactive_teacher}) is True
    if c.course_bound:
        assert await refused(db, INSERT_SHARE, {"id": sid, "sid": c.course_bound[0], "st": c.course_bound[1], "t": c.teacher}) is True   # course-bound
    assert await refused(db, INSERT_SHARE, {"id": sid, "sid": c.sub, "st": c.student, "t": c.teacher}) is False             # the valid one is accepted


async def test_share_lifecycle_unique_open_revoke_immutability_and_no_delete(ctx):
    db, c = ctx
    first = str(uuid.uuid4())
    await db.execute(text(INSERT_SHARE), {"id": first, "sid": c.sub, "st": c.student, "t": c.teacher})
    assert await refused(db, INSERT_SHARE, {"id": str(uuid.uuid4()), "sid": c.sub, "st": c.student, "t": c.teacher}) is True        # one open share per (submission, teacher)
    assert await refused(db, "update speaking_submission_shares set expires_at = expires_at + interval '1 day' where id = :i", {"i": first}) is True
    assert await refused(db, "update speaking_submission_shares set teacher_id = :t where id = :i", {"i": first, "t": c.other_teacher or c.teacher}) is True
    assert await refused(db, "delete from speaking_submission_shares where id = :i", {"i": first}) is True
    await db.execute(text("update speaking_submission_shares set revoked_at = now() where id = :i"), {"i": first})
    assert await refused(db, "update speaking_submission_shares set revoked_at = null where id = :i", {"i": first}) is True         # stays revoked
    assert await refused(db, INSERT_SHARE, {"id": str(uuid.uuid4()), "sid": c.sub, "st": c.student, "t": c.teacher}) is False       # re-share after revoke = new row


async def test_run_identity_guard_and_primary_vs_rescore_uniqueness(ctx):
    db, c = ctx
    base = {"sid": c.sub, "ev": None}   # in-progress runs have no evaluation yet
    # a primary 'original' run must belong to the submission owner (student)
    assert await refused(db, INSERT_RUN, {**base, "id": str(uuid.uuid4()), "uid": c.teacher, "kind": "original", "cid": str(uuid.uuid4()), "st": "in_progress"}) is True
    ok_id = str(uuid.uuid4())
    await db.execute(text(INSERT_RUN), {**base, "id": ok_id, "uid": c.student, "kind": "original", "cid": str(uuid.uuid4()), "st": "in_progress"})
    # a second live primary run for the same submission is refused
    assert await refused(db, INSERT_RUN, {**base, "id": str(uuid.uuid4()), "uid": c.student, "kind": "teacher_self", "cid": str(uuid.uuid4()), "st": "in_progress"}) is True
    # a re-score by the owner is refused; by a teacher/admin who is not the owner it is accepted; a second in-flight one by the same teacher is refused
    assert await refused(db, INSERT_RUN, {**base, "id": str(uuid.uuid4()), "uid": c.student, "kind": "teacher_rescore", "cid": str(uuid.uuid4()), "st": "in_progress"}) is True
    await db.execute(text(INSERT_RUN), {**base, "id": str(uuid.uuid4()), "uid": c.teacher, "kind": "teacher_rescore", "cid": str(uuid.uuid4()), "st": "in_progress"})
    assert await refused(db, INSERT_RUN, {**base, "id": str(uuid.uuid4()), "uid": c.teacher, "kind": "teacher_rescore", "cid": str(uuid.uuid4()), "st": "in_progress"}) is True
    # a completed re-score needs an evaluation; completed re-scores are unlimited
    assert await refused(db, "insert into speaking_evaluation_runs (id, submission_id, user_id, run_kind, correlation_id, status, prompt_profile, prompt_hash, schema_hash, actual_model_ref, completed_at) "
                         "values (:id,:sid,:uid,'teacher_rescore',:cid,'completed','p','" + H64 + "','" + H64 + "','qwen3:8b', now())",
                         {"id": str(uuid.uuid4()), "sid": c.sub, "uid": c.teacher, "cid": str(uuid.uuid4())}) is True
    for _ in range(3):
        await db.execute(text(INSERT_RUN), {**base, "id": str(uuid.uuid4()), "uid": c.teacher, "kind": "teacher_rescore", "cid": str(uuid.uuid4()), "st": "completed", "ev": '{"overall_score": 50}'})
    # correlation ids are unique
    cid = str(uuid.uuid4())
    await db.execute(text(INSERT_RUN), {**base, "id": str(uuid.uuid4()), "uid": c.teacher, "kind": "teacher_rescore", "cid": cid, "st": "completed", "ev": '{"overall_score": 1}'})
    assert await refused(db, INSERT_RUN, {**base, "id": str(uuid.uuid4()), "uid": c.teacher, "kind": "teacher_rescore", "cid": cid, "st": "completed", "ev": '{"overall_score": 1}'}) is True


async def test_run_guard_freezes_identity_and_finished_rows_and_forbids_delete(ctx):
    db, c = ctx
    rid = str(uuid.uuid4())
    await db.execute(text(INSERT_RUN), {"id": rid, "sid": c.sub, "uid": c.student, "kind": "original", "cid": str(uuid.uuid4()), "st": "in_progress", "ev": None})
    assert await refused(db, "update speaking_evaluation_runs set run_kind = 'teacher_self' where id = :i", {"i": rid}) is True
    assert await refused(db, "update speaking_evaluation_runs set correlation_id = gen_random_uuid() where id = :i", {"i": rid}) is True
    await db.execute(text("update speaking_evaluation_runs set status='completed', actual_model_ref='qwen3:8b', completed_at=now(), evaluation = cast('{\"overall_score\": 70}' as jsonb), quota_charged = true where id = :i"), {"i": rid})
    assert await refused(db, "update speaking_evaluation_runs set evaluation = cast('{}' as jsonb) where id = :i", {"i": rid}) is True    # finished rows are immutable
    assert await refused(db, "delete from speaking_evaluation_runs where id = :i", {"i": rid}) is True


async def test_the_official_submission_row_is_untouched_by_run_and_share_activity(ctx):
    db, c = ctx
    before = (await db.execute(text("select status::text, evaluation::text, transcript_text, lesson_id from speaking_submissions where id = :i"), {"i": c.sub})).first()
    await db.execute(text(INSERT_SHARE), {"id": str(uuid.uuid4()), "sid": c.sub, "st": c.student, "t": c.teacher})
    await db.execute(text(INSERT_RUN), {"id": str(uuid.uuid4()), "sid": c.sub, "uid": c.teacher, "kind": "teacher_rescore", "cid": str(uuid.uuid4()), "st": "completed", "ev": '{"overall_score": 9}'})
    after = (await db.execute(text("select status::text, evaluation::text, transcript_text, lesson_id from speaking_submissions where id = :i"), {"i": c.sub})).first()
    assert tuple(before) == tuple(after)


async def test_the_real_sqlrunstore_writes_a_run_the_database_accepts(ctx):
    """SqlRunStore against the real guards: the serving decision is written at INSERT (frozen afterwards), completion adds only the actual facts + evaluation,
    failure records the error and the refund flag. FK columns (requested version / option) are NULL here: the scratch copy has no registry binding."""
    from types import SimpleNamespace

    from app.services.speaking.execution_adapters import SqlRunStore
    from app.services.speaking.scoring_execution import ActualIdentity, ExecutionRequest, RunKind

    db, c = ctx
    bind = await db.connection()
    session = AsyncSession(bind=bind, join_transaction_mode="create_savepoint", expire_on_commit=False)   # store.commit() only releases a savepoint
    identity = {"profile": "speaking_eval_v1_template", "prompt_hash": H64, "schema_hash": "b" * 64, "contract_hash": "c" * 64}
    store = SqlRunStore(session, prompt_identity=identity, new_run_id=uuid.uuid4)
    chosen = SimpleNamespace(version_id=None, option_id=None)

    def req(kind, actor):
        return ExecutionRequest(kind, None, str(actor), str(c.sub), str(c.student), "t", "w w w", [], None, str(actor))

    class Ev:
        def model_dump(self, mode="json"):
            return {"overall_score": 61, "max_score": 100}

    ident = ActualIdentity("qwen3-8b", "00000000-0000-0000-0000-000000000000", "v1", "qwen3:8b", "d" * 64, "e" * 64, "speaking-8b")
    cid = str(uuid.uuid4())
    run = await store.create(req(RunKind.TEACHER_RESCORE, c.teacher), chosen, cid, quota_charged=True)
    row = (await session.execute(text("select run_kind, status, quota_charged, prompt_hash, serving_contract_hash, evaluation from speaking_evaluation_runs where id = :i"), {"i": run.run_id})).first()
    assert (row.run_kind, row.status, row.quota_charged, row.prompt_hash, row.serving_contract_hash, row.evaluation) == ("teacher_rescore", "in_progress", True, H64, "c" * 64, None)
    ident_ok = ActualIdentity("qwen3-8b", None, "v1", "qwen3:8b", "d" * 64, "e" * 64, "speaking-8b")
    await store.complete(run, req=req(RunKind.TEACHER_RESCORE, c.teacher), identity=ident_ok, evaluation=Ev(), latency_ms=1234)
    done = (await session.execute(text("select status, actual_model_ref, actual_model_digest, evaluation->>'overall_score' as sc, latency_ms, completed_at is not null as fin from speaking_evaluation_runs where id = :i"), {"i": run.run_id})).first()
    assert (done.status, done.actual_model_ref, done.actual_model_digest, done.sc, done.latency_ms, done.fin) == ("completed", "qwen3:8b", "d" * 64, "61", 1234, True)
    failed = await store.create(req(RunKind.TEACHER_RESCORE, c.teacher), chosen, str(uuid.uuid4()), quota_charged=True)
    await store.fail(failed, error="ValueError: model returned invalid JSON", quota_refunded=True)
    f = (await session.execute(text("select status, error, quota_charged, quota_refunded from speaking_evaluation_runs where id = :i"), {"i": failed.run_id})).first()
    assert (f.status, f.quota_charged, f.quota_refunded) == ("failed", True, True) and "invalid JSON" in f.error
    await session.close()


async def test_share_lifecycle_through_the_real_service_functions_and_authorization(ctx):
    """create_share -> shared-with-me -> authorize_rescore (needs share AND enrolment scope) -> revoke -> refused; expiry; student view of a completed re-score."""
    from types import SimpleNamespace

    import pytest as _pt
    from fastapi import HTTPException

    from app.core.ai_scoring_flags import AiScoringFlags
    from app.models.enums import UserRole
    from app.services.speaking import ai_scoring_service as svc
    from app.services.speaking.execution_adapters import SqlRelationships
    from app.services.speaking.rescore_authorization import Actor, RescoreForbidden, SubmissionRef, authorize_rescore

    db, c = ctx
    pair = (await db.execute(text(
        "select s.id::text, s.user_id::text, co.teacher_id::text from speaking_submissions s join enrollments e on e.user_id = s.user_id "
        "join courses co on co.id = e.course_id join users t on t.id = co.teacher_id where s.lesson_id is null and t.is_active limit 1"))).first()
    if pair is None:
        _pt.skip("scratch data has no free-topic submission of a student enrolled with an active teacher")
    sub_id, student_id, teacher_id = pair
    flags = AiScoringFlags(True, True, True, True, True)
    student = SimpleNamespace(id=uuid.UUID(student_id), role=UserRole.STUDENT)
    teacher = SimpleNamespace(id=uuid.UUID(teacher_id), role=UserRole.TEACHER)
    bind = await db.connection()
    session = AsyncSession(bind=bind, join_transaction_mode="create_savepoint", expire_on_commit=False)
    rel = SqlRelationships(session)
    actor = Actor(teacher_id, "teacher", True, True)
    ref = SubmissionRef(sub_id, student_id, None)

    async def allowed():
        try:
            return await authorize_rescore(actor, ref, rel, allow_free_topic_sharing=True)
        except RescoreForbidden as e:
            return e.code

    assert await allowed() == "no_share"                                                    # enrolment alone is not consent
    out = await svc.create_share(session, student=student, submission_id=uuid.UUID(sub_id), teacher_id=uuid.UUID(teacher_id), days=3, flags=flags)
    assert out["submissionId"] == sub_id
    assert await rel.share_state(teacher_id, sub_id, student_id) == "active" and await allowed() == "student_share"
    mine = await svc.list_shared_with_teacher(session, teacher=teacher, flags=flags)
    assert [m["submissionId"] for m in mine] == [sub_id] and set(mine[0]) == {"shareId", "submissionId", "topic", "submittedAt", "expiresAt"}
    with _pt.raises(HTTPException) as dup:
        await svc.create_share(session, student=student, submission_id=uuid.UUID(sub_id), teacher_id=uuid.UUID(teacher_id), days=3, flags=flags)
    assert dup.value.status_code == 409
    other = (await session.execute(text("select id from users where role::text='teacher' and is_active and id <> :t limit 1"), {"t": teacher_id})).scalar()
    if other:   # a teacher with no enrolment of this student cannot be a share target (O-13)
        linked = (await session.execute(text("select 1 from enrollments e join courses c on c.id=e.course_id where e.user_id=:s and c.teacher_id=:t limit 1"), {"s": student_id, "t": other})).first()
        if linked is None:
            with _pt.raises(HTTPException) as nt:
                await svc.create_share(session, student=student, submission_id=uuid.UUID(sub_id), teacher_id=other, days=3, flags=flags)
            assert nt.value.status_code == 404
    await svc.revoke_share(session, student=student, share_id=uuid.UUID(out["shareId"]), flags=flags)
    assert await rel.share_state(teacher_id, sub_id, student_id) == "revoked" and await allowed() == "share_revoked"
    assert await svc.list_shared_with_teacher(session, teacher=teacher, flags=flags) == []
    await session.execute(text("insert into speaking_submission_shares (id, submission_id, student_id, teacher_id, created_at, expires_at) values (gen_random_uuid(), :s, :st, :t, now() - interval '3 days', now() - interval '1 day')"),
                          {"s": sub_id, "st": student_id, "t": teacher_id})
    assert await rel.share_state(teacher_id, sub_id, student_id) in ("revoked", "expired")
    await session.execute(text(INSERT_RUN), {"id": str(uuid.uuid4()), "sid": sub_id, "uid": teacher_id, "kind": "teacher_rescore", "cid": str(uuid.uuid4()), "st": "completed",
                                             "ev": '{"overall_score": 42, "max_score": 100, "overall_feedback": "ok"}'})
    view = await svc.list_rescores_for_student(session, student=student, submission_id=uuid.UUID(sub_id), flags=flags)
    assert len(view) == 1 and view[0]["overallScore"] == 42 and view[0]["isOfficialGrade"] is False and teacher_id not in repr(view)
    with _pt.raises(HTTPException):
        await svc.list_rescores_for_student(session, student=SimpleNamespace(id=uuid.uuid4(), role=UserRole.STUDENT), submission_id=uuid.UUID(sub_id), flags=flags)
    await session.close()
