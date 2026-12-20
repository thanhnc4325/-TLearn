"""Admin AI Center dataset creation workflow (Master 4) against a REAL scratch PostgreSQL, through the real router. Synthetic metadata only; no record, audio or transcript of a
real person is ever created here. Skipped unless TLEARN_SCRATCH_DB_TEST=1 (conftest guard)."""
import uuid

import pytest
from conftest import SCRATCH
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_ai_dataset_pg import silver_set, tag_covering_splits

from app.api.v1 import admin_ai_center
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import UserRole
from app.services.ai.training import dataset_service as ds

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
C = "/api/v1/admin/ai/center"
_STATE: dict = {}
SOURCE = {"origin": "synthetic_generated", "description": "synthetic transcripts for the workflow test", "contains_personal_data": False, "expected_records": 296}


async def _db_override():
    async with _STATE["factory"]() as session:
        yield session


@pytest.fixture(autouse=True)
def _wire(db_engine):
    _STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)


def client(user):
    app = FastAPI()
    app.include_router(admin_ai_center.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = _db_override
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def idem() -> dict:
    return {"Idempotency-Key": f"k-{uuid.uuid4().hex}"}


def body(name: str, **over) -> dict:
    return {"name": name, "description": "workflow test dataset", "source": SOURCE, "reason": "dataset workflow test", **over}


def fresh_name() -> str:
    return f"m4-{uuid.uuid4().hex[:10]}"


@pytest.mark.asyncio
async def test_only_an_admin_can_use_the_workflow(db, make_user):
    for role in (UserRole.STUDENT, UserRole.TEACHER):
        user = await make_user(role)
        async with client(user) as c:
            assert (await c.post(f"{C}/datasets", json=body(fresh_name()), headers=idem())).status_code == 403
            assert (await c.post(f"{C}/datasets/{uuid.uuid4()}/versions", json={"source": SOURCE, "reason": "not allowed"}, headers=idem())).status_code == 403
            assert (await c.post(f"{C}/datasets/versions/{uuid.uuid4()}/declaration", json={"source": SOURCE, "reason": "not allowed"}, headers=idem())).status_code == 403


@pytest.mark.asyncio
async def test_create_dataset_makes_metadata_and_a_draft_version_with_history_and_is_idempotent(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    name = fresh_name()
    async with client(admin) as c:
        h = idem()
        r = await c.post(f"{C}/datasets", json=body(name), headers=h)
        assert r.status_code == 201, r.text
        out = r.json()
        assert out["status"] == "draft" and out["version_no"] == 1 and out["records"] == 0
        again = await c.post(f"{C}/datasets", json=body(name), headers=h)
        assert again.status_code == 201 and again.json()["version_id"] == out["version_id"] and again.json()["replayed"] is True
        assert (await db.execute(text("select count(*) from ai_datasets where name = :n"), {"n": name})).scalar() == 1
        d = (await c.get(f"{C}/datasets/versions/{out['version_id']}")).json()
        assert d["version"]["status"] == "draft" and d["record_count"] == 0 and d["eligible_for_training"] is False
        assert d["declaration"]["source"]["origin"] == "synthetic_generated" and d["declaration"]["schema"]["categories"] == {"content": 40.0, "grammar": 25.0, "vocabulary": 20.0, "fluency": 15.0}
        assert d["declaration"]["revision"] == 1 and [h_["action"] for h_ in d["history"]] == ["dataset.create"] and d["history"][0]["outcome"] == "ok"
        listing = (await c.get(f"{C}/datasets")).json()
        assert any(x["name"] == name and x["versions"][0]["status"] == "draft" for x in listing)
        taken = await c.post(f"{C}/datasets", json=body(name), headers=idem())
        assert taken.status_code == 409 and taken.json()["detail"]["code"] == "dataset_name_taken"


@pytest.mark.asyncio
async def test_invalid_metadata_gold_data_and_personal_data_are_refused_before_anything_is_written(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    n0 = (await db.execute(text("select count(*) from ai_datasets"))).scalar()
    async with client(admin) as c:
        cases = [
            body("Bad Name!"), body("ab"), body(fresh_name(), kind="teacher_gold"), body(fresh_name(), kind="mixed"), body(fresh_name(), task="tutor_chat"),
            body(fresh_name(), source={**SOURCE, "origin": "teacher_recorded"}), body(fresh_name(), source={**SOURCE, "origin": "student_audio"}),
            body(fresh_name(), data_schema={"label_kind": "gold"}), body(fresh_name(), data_schema={"categories": {"content": 10.0, "grammar": 25.0, "vocabulary": 20.0, "fluency": 15.0}}),
            body(fresh_name(), extra_field="x"), body(fresh_name(), reason="x"),
        ]
        for b in cases:
            r = await c.post(f"{C}/datasets", json=b, headers=idem())
            assert r.status_code == 422, (b.get("name"), r.status_code, r.text[:160])
        pd = await c.post(f"{C}/datasets", json=body(fresh_name(), source={**SOURCE, "contains_personal_data": True}), headers=idem())
        assert pd.status_code == 409 and pd.json()["detail"]["code"] == "personal_data_not_permitted"
        assert (await c.post(f"{C}/datasets", json=body(fresh_name()))).status_code == 422                      # Idempotency-Key is mandatory
    assert (await db.execute(text("select count(*) from ai_datasets"))).scalar() == n0, "nothing may be written by a refused request"


@pytest.mark.asyncio
async def test_a_draft_declaration_is_revised_with_history_and_a_locked_version_is_never_changed(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    async with client(admin) as c:
        out = (await c.post(f"{C}/datasets", json=body(fresh_name()), headers=idem())).json()
        upd = await c.post(f"{C}/datasets/versions/{out['version_id']}/declaration", json={"source": {**SOURCE, "description": "second revision of the declaration"}, "reason": "clarify the source"}, headers=idem())
        assert upd.status_code == 200 and upd.json()["revision"] == 2
        d = (await c.get(f"{C}/datasets/versions/{out['version_id']}")).json()
        assert d["declaration"]["revision"] == 2 and d["declaration"]["source"]["description"].startswith("second") and [x["action"] for x in d["history"]] == ["dataset.create", "dataset.declaration"]

        # a locked version (created with the controlled pipeline) cannot be touched, and its stored row stays byte-identical
        tag = tag_covering_splits(7, groups=30)
        v = await ds.create_dataset(db, name=fresh_name(), kind="synthetic_silver")
        ver = await ds.create_version(db, dataset_id=v.id)
        await ds.ingest(db, version_id=ver.id, records=silver_set(tag))
        await ds.validate_version(db, version_id=ver.id)
        locked = await ds.lock_version(db, version_id=ver.id, seed=7)
        await db.commit()
        before = (await db.execute(text("select status, content_sha256, manifest::text, validation::text from ai_dataset_versions where id = :v"), {"v": ver.id})).one()
        refused = await c.post(f"{C}/datasets/versions/{ver.id}/declaration", json={"source": SOURCE, "reason": "try to overwrite a locked version"}, headers=idem())
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "version_locked"
        after = (await db.execute(text("select status, content_sha256, manifest::text, validation::text from ai_dataset_versions where id = :v"), {"v": ver.id})).one()
        assert tuple(before) == tuple(after) and before[0] == "locked" and locked.content_sha256 == before[1]
        assert (await c.post(f"{C}/datasets/versions/{uuid.uuid4()}/declaration", json={"source": SOURCE, "reason": "unknown version"}, headers=idem())).status_code == 404


@pytest.mark.asyncio
async def test_locking_keeps_the_declaration_and_does_not_change_the_content_hash(db, make_user):
    """The declaration lives in the draft manifest and survives the lock; content_sha256 (identity of the data) does not depend on it."""
    admin = await make_user(UserRole.ADMIN)
    tag = tag_covering_splits(5, groups=30)
    async with client(admin) as c:
        out = (await c.post(f"{C}/datasets", json=body(fresh_name()), headers=idem())).json()
        vid = uuid.UUID(out["version_id"])
        await ds.ingest(db, version_id=vid, records=silver_set(tag))
        await ds.validate_version(db, version_id=vid)
        locked = await ds.lock_version(db, version_id=vid, seed=5)
        await db.commit()
        d = (await c.get(f"{C}/datasets/versions/{vid}")).json()
        assert d["version"]["status"] == "locked" and d["declaration"]["source"]["origin"] == "synthetic_generated" and d["record_count"] > 0
        assert d["version"]["content_sha256"] == locked.content_sha256 and await ds.verify_version(db, version_id=vid) is True
        assert d["eligible_for_training"] is True


@pytest.mark.asyncio
async def test_new_versions_are_numbered_one_open_version_at_a_time_and_copy_the_schema(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    tag = tag_covering_splits(3, groups=30)
    async with client(admin) as c:
        first = (await c.post(f"{C}/datasets", json=body(fresh_name()), headers=idem())).json()
        dsid = first["dataset_id"]
        blocked = await c.post(f"{C}/datasets/{dsid}/versions", json={"source": SOURCE, "reason": "second version while the first is a draft"}, headers=idem())
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "open_version_exists"
        vid = uuid.UUID(first["version_id"])
        await ds.ingest(db, version_id=vid, records=silver_set(tag))
        await ds.validate_version(db, version_id=vid)
        await ds.lock_version(db, version_id=vid, seed=3)
        await db.commit()
        h = idem()
        v2 = await c.post(f"{C}/datasets/{dsid}/versions", json={"source": {**SOURCE, "description": "second data release"}, "reason": "new data release"}, headers=h)
        assert v2.status_code == 201 and v2.json()["version_no"] == 2 and v2.json()["status"] == "draft"
        assert (await c.post(f"{C}/datasets/{dsid}/versions", json={"source": SOURCE, "reason": "new data release"}, headers=h)).json()["replayed"] is True
        d2 = (await c.get(f"{C}/datasets/versions/{v2.json()['version_id']}")).json()
        assert d2["declaration"]["schema"]["record_schema"] == "speaking_rubric_v1" and d2["version"]["version_no"] == 2
        assert (await c.post(f"{C}/datasets/{uuid.uuid4()}/versions", json={"source": SOURCE, "reason": "unknown dataset"}, headers=idem())).status_code == 404
        # version 1 is untouched
        d1 = (await c.get(f"{C}/datasets/versions/{first['version_id']}")).json()
        assert d1["version"]["status"] == "locked" and d1["declaration"]["revision"] == 1


@pytest.mark.asyncio
async def test_the_workflow_never_accepts_records_and_exposes_no_delete_or_overwrite_route(db, make_user):
    routes = {(m, r.path) for r in admin_ai_center.router.routes for m in r.methods}
    assert not any(m in ("DELETE", "PUT", "PATCH") for m, _ in routes)
    assert not any("records" in p or "items" in p or "upload" in p for _, p in routes)
