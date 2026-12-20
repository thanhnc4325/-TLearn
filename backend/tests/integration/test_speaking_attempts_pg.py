"""Round 10: the speaking-evaluation ATTEMPT audit on a scratch PostgreSQL (migration x6t0p2r4n6s8). Synthetic users/submissions only."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.models.enums import UserRole
from app.services.speaking.execution_adapters import SqlRunStore
from app.services.speaking.scoring_execution import RunHandle

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


async def _run(db, make_user):
    u = await make_user(UserRole.STUDENT)
    s, r = uuid.uuid4(), uuid.uuid4()
    await db.execute(text("insert into speaking_submissions (id,user_id,topic,audio_file_path,status,submitted_at) values (:s,:u,'t','/a.wav','processing',now())"), {"s": s, "u": u.id})
    await db.execute(text("insert into speaking_evaluation_runs (id,submission_id,user_id) values (:r,:s,:u)"), {"r": r, "s": s, "u": u.id})
    await db.commit()
    return r


def _ins(run, no, kind, reason, outcome="valid"):
    now = datetime.now(UTC)
    return text("insert into speaking_evaluation_attempts (run_id,attempt_no,kind,retry_reason,started_at,completed_at,outcome) values (:r,:n,:k,:why,:st,:ct,:o)"), \
        {"r": run, "n": no, "k": kind, "why": reason, "st": now, "ct": now + timedelta(seconds=1), "o": outcome}


async def test_one_initial_and_one_retry_are_allowed_and_a_third_is_not(db, make_user):
    run = await _run(db, make_user)
    for args in (_ins(run, 1, "initial", None, "malformed"), _ins(run, 2, "format_retry", "schema", "valid")):
        await db.execute(*args)
    await db.commit()
    for bad in (_ins(run, 3, "format_retry", "schema"), _ins(run, 2, "format_retry", "schema")):
        with pytest.raises((IntegrityError, DBAPIError)):
            await db.execute(*bad)
        await db.rollback()


@pytest.mark.parametrize("no,kind,reason", [(1, "format_retry", "schema"), (1, "initial", "schema"), (2, "initial", None), (2, "format_retry", None), (2, "format_retry", "weird")])
async def test_kind_and_reason_must_match_the_attempt_number(db, make_user, no, kind, reason):
    run = await _run(db, make_user)
    with pytest.raises((IntegrityError, DBAPIError)):
        await db.execute(*_ins(run, no, kind, reason))
    await db.rollback()


async def test_rows_are_append_only(db, make_user):
    run = await _run(db, make_user)
    await db.execute(*_ins(run, 1, "initial", None))
    await db.commit()
    for sql in ("update speaking_evaluation_attempts set outcome='failed' where run_id=:r", "delete from speaking_evaluation_attempts where run_id=:r"):
        with pytest.raises((IntegrityError, DBAPIError)):
            await db.execute(text(sql), {"r": run})
        await db.rollback()


async def test_store_records_attempts_idempotently_and_content_free(db, make_user):
    run = await _run(db, make_user)
    now = datetime.now(UTC)
    attempts = [
        {"attempt_no": 1, "kind": "initial", "retry_reason": None, "problems": ["schema", "duplicate category"], "started_at": now, "completed_at": now, "outcome": "malformed", "failure_reason": "malformed:schema"},
        {"attempt_no": 2, "kind": "format_retry", "retry_reason": "schema", "problems": [], "started_at": now, "completed_at": now, "outcome": "valid", "failure_reason": None},
    ]
    store = SqlRunStore(db, prompt_identity={}, new_run_id=uuid.uuid4)
    await store.record_attempts(RunHandle(str(run), str(uuid.uuid4())), attempts)
    await store.record_attempts(RunHandle(str(run), str(uuid.uuid4())), attempts)   # a repeated call (e.g. after a crash) adds nothing
    rows = (await db.execute(text("select attempt_no, kind, outcome, retry_reason from speaking_evaluation_attempts where run_id=:r order by attempt_no"), {"r": run})).all()
    assert [tuple(r) for r in rows] == [(1, "initial", "malformed", None), (2, "format_retry", "valid", "schema")]


async def test_a_run_with_attempts_cannot_be_deleted(db, make_user):
    run = await _run(db, make_user)
    await db.execute(*_ins(run, 1, "initial", None))
    await db.commit()
    with pytest.raises((IntegrityError, DBAPIError)):
        await db.execute(text("delete from speaking_evaluation_runs where id=:r"), {"r": run})
    await db.rollback()
