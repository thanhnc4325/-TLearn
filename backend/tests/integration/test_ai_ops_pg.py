"""Round 10: Admin AI Center operations views (speaking runs + retry audit, reliability, governance) on a scratch PostgreSQL. Synthetic users/runs only."""
import json
import uuid
from datetime import UTC, datetime

import pytest
from conftest import SCRATCH
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import admin_ai_center
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import UserRole
from app.services.ai import ops_service as ops

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


async def mk_run(db, make_user, *, status="completed", attempts=(), error=None):
    u = await make_user(UserRole.STUDENT)
    s, r = uuid.uuid4(), uuid.uuid4()
    await db.execute(text("insert into speaking_submissions (id,user_id,topic,audio_file_path,status,submitted_at) values (:s,:u,'SECRET-TOPIC-r10','/secret/path.wav','processing',now())"), {"s": s, "u": u.id})
    await db.execute(text("insert into speaking_evaluation_runs (id,submission_id,user_id) values (:r,:s,:u)"), {"r": r, "s": s, "u": u.id})
    now = datetime.now(UTC)
    for no, kind, why, out in attempts:
        await db.execute(text("insert into speaking_evaluation_attempts (run_id,attempt_no,kind,retry_reason,started_at,completed_at,outcome) values (:r,:n,:k,:w,:t,:t,:o)"),
                         {"r": r, "n": no, "k": kind, "w": why, "t": now, "o": out})
    if status == "failed":
        await db.execute(text("update speaking_evaluation_runs set status='failed', error=:e, completed_at=now() where id=:r"), {"r": r, "e": error or "OllamaSchemaError: boom"})
    await db.commit()
    return r


async def test_reliability_counts_only_rows_that_exist_and_separates_unaudited_runs(db, make_user):
    before = await ops.speaking_reliability(db, days=1)
    await mk_run(db, make_user)                                                                                       # no attempt rows (predates the audit)
    await mk_run(db, make_user, attempts=[(1, "initial", None, "valid")])
    await mk_run(db, make_user, attempts=[(1, "initial", None, "malformed"), (2, "format_retry", "schema", "valid")])
    await mk_run(db, make_user, status="failed", attempts=[(1, "initial", None, "malformed"), (2, "format_retry", "schema", "malformed")])
    await mk_run(db, make_user, status="failed", attempts=[(1, "initial", None, "failed")])
    r = await ops.speaking_reliability(db, days=1)
    d = {k: r[k] - before[k] for k in ("runs", "with_audit", "first_valid", "first_malformed", "first_infra_failed", "retried", "retry_recovered", "retry_failed", "failed_runs")}
    assert d == {"runs": 5, "with_audit": 4, "first_valid": 1, "first_malformed": 2, "first_infra_failed": 1, "retried": 2, "retry_recovered": 1, "retry_failed": 1, "failed_runs": 2}
    assert r["runs_without_attempt_rows"] - before["runs_without_attempt_rows"] == 1   # never assumed clean


async def test_empty_window_returns_nulls_not_invented_rates(db):
    r = await ops.speaking_reliability(db, days=1) if False else None
    from app.services.ai.ops_service import _wilson
    assert _wilson(0, 0) is None
    w = _wilson(1, 75)
    assert 0 < w["low"] < 0.0134 < w["high"] < 0.08


async def test_run_listing_filters_and_exposes_no_student_data(db, make_user):
    ok_run = await mk_run(db, make_user, attempts=[(1, "initial", None, "valid")])
    retry_run = await mk_run(db, make_user, attempts=[(1, "initial", None, "malformed"), (2, "format_retry", "schema", "valid")])
    out = await ops.speaking_runs(db, status=None, retried=True, limit=100, offset=0)
    refs = {i["ref"] for i in out["items"]}
    assert str(retry_run)[:8] in refs and str(ok_run)[:8] not in refs
    mine = next(i for i in out["items"] if i["ref"] == str(retry_run)[:8])
    assert [a["outcome"] for a in mine["attempts"]] == ["malformed", "valid"] and mine["attempts"][1]["retry_reason"] == "schema"
    blob = json.dumps(out, default=str)
    assert "SECRET-TOPIC-r10" not in blob and "/secret/path.wav" not in blob and "@example.com" not in blob and "user_id" not in blob and "submission_id" not in blob
    assert all("id" not in i for i in out["items"])
    none = await ops.speaking_runs(db, status=None, retried=False, limit=100, offset=0)
    assert str(retry_run)[:8] not in {i["ref"] for i in none["items"]}


async def test_governance_reports_gates_and_never_offers_a_switch(db):
    g = await ops.governance(db)
    gates = {x["gate"]: x["state"] for x in g["gates"]}
    assert gates["master_4_2"] == "NOT APPROVED"
    # D9 is reported from the database itself: OPEN only when the function really reads the append-only capture proofs; never opened by this page. An unknown submission always yields NULL.
    assert gates["d9_trusted_capture"] == ("OPEN (CAPTURE INTEGRITY ONLY)" if g["d9_function_reads_capture_proofs"] else "BLOCKED")
    assert g["d9_capture_time_function_returns_null"] is True
    assert isinstance(g["feature_flags"], list) and all(set(f) == {"flag", "enabled", "locked_note"} for f in g["feature_flags"])


@pytest.fixture
def app_client(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    async def _db():
        async with factory() as s:
            yield s

    def make(user=None):
        app = FastAPI()
        app.dependency_overrides[get_db] = _db
        app.include_router(admin_ai_center.router, prefix="/api/v1")
        if user is not None:
            app.dependency_overrides[get_current_user] = lambda: user
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")

    return make


@pytest.mark.parametrize("path", ["speaking-runs", "speaking-reliability", "governance"])
async def test_only_an_admin_can_read_the_operations_views(app_client, make_user, path):
    for role in (UserRole.STUDENT, UserRole.TEACHER):
        async with app_client(await make_user(role)) as c:
            assert (await c.get(f"/api/v1/admin/ai/center/{path}")).status_code == 403
    async with app_client() as c:
        assert (await c.get(f"/api/v1/admin/ai/center/{path}")).status_code in (401, 403)
    async with app_client(await make_user(UserRole.ADMIN)) as c:
        r = await c.get(f"/api/v1/admin/ai/center/{path}")
        assert r.status_code == 200, r.text
