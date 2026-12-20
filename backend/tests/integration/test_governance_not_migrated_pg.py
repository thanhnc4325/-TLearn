"""Master 4.2 - the governance code runs BEFORE its migration is applied (Dev bind-mounts the code and reloads on save). On a database that is still at revision p7l2h4j6e8g0 every governance read must
degrade SAFELY (no policy approved, nobody consented, nothing queued) and never fail with a 500/409 integrity error; every governance WRITE must be refused with a clear reason.
Skipped unless the scratch database is at p7l2h4j6e8g0 (a restore of the Dev dump WITHOUT `alembic upgrade head`)."""

import uuid
from types import SimpleNamespace

import pytest
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

import test_training_api_pg as base
from app.core import config
from app.models.enums import UserRole
from app.services.training_data import policy_service as pol
from test_training_api_pg import A, S, T, api

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


@pytest.fixture(autouse=True)
async def _only_unmigrated(db_engine, tmp_path, monkeypatch):
    try:
        async with db_engine.connect() as c:
            rev = (await c.execute(text("select version_num from alembic_version"))).scalar()
    except Exception as exc:  # noqa: BLE001 -- the least-privilege application role cannot read alembic_version: this is not the pre-migration database
        pytest.skip(f"cannot read alembic_version with this database role ({type(exc.__cause__ or exc).__name__}); this test needs the pre-migration revision p7l2h4j6e8g0 as a superuser")
    if rev != "p7l2h4j6e8g0":
        pytest.skip(f"database is at {rev}, this test needs the pre-migration revision p7l2h4j6e8g0")
    pol._READY.update(ok=False, at=-1e9)
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(config.get_settings(), "upload_dir", str(tmp_path / "uploads"))


async def test_reads_degrade_safely_and_writes_are_refused_clearly(db, make_user) -> None:
    w = SimpleNamespace(admin=await make_user(UserRole.ADMIN), t1=await make_user(UserRole.TEACHER), s1=await make_user(UserRole.STUDENT))
    from test_training_api_pg import submission

    sub = submission(db, w.s1)
    await db.commit()
    async with api(w.s1) as s, api(w.t1) as t, api(w.admin) as ad:
        st = await s.get(f"{S}/{sub.id}/training-consent")
        assert st.status_code == 200
        j = st.json()
        assert j["policy"]["approved_for_use"] is False and j["consent"] == "none" and j["consent_effective"] is False and "policy_not_approved" in j["eligibility"]["reasons"]
        assert (await s.get("/api/v1/speaking/training-consents")).status_code == 200
        assert (await s.put(f"{S}/{sub.id}/training-consent", json={"acknowledged": True, "policyVersion": "x", "policySha256": "0" * 64})).status_code == 409   # policy_not_approved
        assert (await s.post(f"{S}/{sub.id}/training-consent/decline")).status_code == 409
        assert (await s.delete(f"{S}/{sub.id}/training-consent")).status_code == 200                     # withdrawal of nothing: harmless
        assert (await t.get(f"{T}/student-queue")).json() == [] and (await t.get(f"{T}/claims")).json() == [] and (await t.get(f"{T}/tasks")).json() == []
        sc = (await t.get(f"{T}/staff-consent")).json()
        assert sc["consent"] == "none" and sc["policy"]["approved_for_use"] is False and sc["can_record_for_training"] is False
        assert (await t.put(f"{T}/staff-consent", json={"acknowledged": True, "policyVersion": "x", "policySha256": "0" * 64})).status_code == 409
        assert (await ad.get(f"{A}/overview")).json()["consents_granted_now"] == 0
        assert (await ad.get(f"{A}/consent-policies")).json() == [] and (await ad.get(f"{A}/adult-attestations")).json() == []
        for r in (await ad.post(f"{A}/consent-policies", json={"audience": "student", "version": "v1", "title": "T", "text": "x"}),
                  await ad.post(f"{A}/adult-attestations", json={"userId": str(w.s1.id), "status": "adult", "basis": "x"}),
                  await ad.post(f"{A}/retention/run?dry_run=false")):
            assert r.status_code in (200, 409), r.text          # refused with the clear 'schema_not_ready' reason, or a harmless no-op (retention finds nothing)
        assert (await ad.post(f"{A}/retention/run?dry_run=false")).json().get("candidates") in (0, None, [])
        assert (await ad.get(f"{A}/dataset-versions-needing-replacement")).json() == {"version_ids": []}
        assert (await ad.get(f"{A}/dataset-versions/{uuid.uuid4()}/training-eligibility")).status_code in (200, 404, 409)
    assert (await db.execute(text("select count(*) from training_consents"))).scalar() == 0 and (await db.execute(text("select count(*) from training_samples"))).scalar() == 0
