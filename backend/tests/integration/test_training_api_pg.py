"""API integration tests for the training-data HTTP layer: the REAL routers + REAL services + a
scratch PostgreSQL (ASGI in-process; only the authentication dependency is overridden to inject a
user loaded from the scratch DB). Synthetic data only. Not browser tests.

Settings are tweaked per test (upload dir -> tmp, limits, consent-policy approval) on the settings
object, never on the environment or any file.
"""

import asyncio
import hashlib
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import consent_helpers as ch
from conftest import SCRATCH, build_zip, sine_wav, unique_wav
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import training_admin, training_student, training_teacher
from app.core import config
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.models.speaking import SpeakingSubmission
from app.models.training_data import TrainingSample
from app.services.training_data import consent_policy

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
P = "/api/v1"
A, T, S = f"{P}/admin/training-data", f"{P}/teacher/training-data", f"{P}/speaking/submissions"
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}


_STATE: dict = {}


async def _db_override():
    """Each test gets sessions from ITS OWN engine/event loop (the app's module-level engine would be
    bound to the first test's loop). Still a real PostgreSQL -- the scratch one."""
    async with _STATE["factory"]() as session:
        yield session


@pytest.fixture(autouse=True)
def _wire_db(db_engine):
    _STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)


def make_app(user=None) -> FastAPI:
    app = FastAPI()
    app.dependency_overrides[get_db] = _db_override
    for r in (training_admin.router, training_teacher.router, training_student.router):
        app.include_router(r, prefix=P)
    app.include_router(training_student.overview_router, prefix=P)
    app.include_router(training_student.participation_router, prefix=P)
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    return app


def api(user=None) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=make_app(user)), base_url="http://t")


@pytest.fixture(autouse=True)
def _settings(tmp_path, monkeypatch):
    s = config.get_settings()
    monkeypatch.setattr(s, "upload_dir", str(tmp_path / "uploads"))
    return s


@pytest.fixture
async def users(make_user):
    from types import SimpleNamespace

    u = SimpleNamespace(
        admin=await make_user(UserRole.ADMIN), t1=await make_user(UserRole.TEACHER), t2=await make_user(UserRole.TEACHER),
        s1=await make_user(UserRole.STUDENT), s2=await make_user(UserRole.STUDENT))
    async with _STATE["factory"]() as session:    # Master 4.2: an approved student policy, attested adults and staff consent exist BEFORE any recording
        await ch.ensure_policy(session, u.admin)
        await ch.ensure_adult(session, u.admin, u.s1)
        await ch.ensure_adult(session, u.admin, u.s2)
        await ch.grant_staff_consent(session, u.t1, admin=u.admin)
        await ch.grant_staff_consent(session, u.t2, admin=u.admin)
    return u


def asr_zip(tmp: Path, n: int = 3) -> Path:
    files, rows = {}, ["audio,transcript,speaker_id"]
    for i in range(n):
        files[f"audio/u{i}.wav"] = unique_wav(tmp, f"w{i}-{uuid.uuid4().hex[:4]}.wav")
        rows.append(f"audio/u{i}.wav,hello number {i},spk{i % 2}")
    files["metadata.csv"] = ("\n".join(rows) + "\n").encode()
    return build_zip(tmp / f"p-{uuid.uuid4().hex[:6]}.zip", files)


async def create_import(c, name=None, task="asr"):
    r = await c.post(f"{A}/external-imports", json={"name": name or f"api-{uuid.uuid4().hex[:8]}", "provider": "unit-test",
                                                    "datasetVersion": "v1", "language": "en", "intendedTask": task})
    assert r.status_code == 201, r.text
    return r.json()


async def upload(c, import_id, path: Path, name="package.zip"):
    return await c.post(f"{A}/external-imports/{import_id}/package", files={"file": (name, path.read_bytes(), "application/zip")})


# =============================== DS-2: External Dataset Import over HTTP ===============================


async def test_ds2_flow_authorization_and_explicit_license(db, users, tmp_path) -> None:
    async with api(users.t1) as t, api(users.s1) as st:
        body = {"name": "x", "provider": "p", "datasetVersion": "v", "language": "en", "intendedTask": "asr"}
        assert (await t.post(f"{A}/external-imports", json=body)).status_code == 403
        assert (await st.post(f"{A}/external-imports", json=body)).status_code == 403
    async with api(users.admin) as c, api(users.t1) as t:
        before = len(( await c.get(f"{A}/datasets")).json())
        imp = await create_import(c)
        iid = imp["id"]
        assert imp["status"] == "uploaded" and imp["license_reviewed"] is False
        r = await upload(c, iid, asr_zip(tmp_path))
        assert r.status_code == 200 and r.json()["status"] == "validated", r.text
        assert r.json()["stats"]["records"] == {"total": 3, "valid": 3, "invalid": 0, "duplicate": 0}
        assert (await upload(c, iid, asr_zip(tmp_path))).status_code == 409  # a validated import takes no second package

        det = (await c.get(f"{A}/external-imports/{iid}")).json()
        assert det["approved_samples"] == 0 and det["timeline"][0]["event"] == "created"
        recs = (await c.get(f"{A}/external-imports/{iid}/records?status=valid&page=1&page_size=2")).json()
        assert len(recs["records"]) == 2 and recs["import"]["status"] == "validated"

        # nothing is automatic: approval without a reviewed license is refused
        assert (await c.post(f"{A}/external-imports/{iid}/approve")).status_code == 409
        lic = {"licenseName": "CC-BY-4.0 (synthetic)", "usageRights": "tests only", "legalBasis": "synthetic data"}
        assert (await c.post(f"{A}/external-imports/{iid}/license-review", json=lic)).status_code == 422  # `confirmed` missing
        assert (await c.post(f"{A}/external-imports/{iid}/license-review", json={**lic, "confirmed": False})).status_code == 422
        assert (await c.post(f"{A}/external-imports/{iid}/license-review", json={**lic, "licenseName": "", "confirmed": True})).status_code == 422
        assert (await t.post(f"{A}/external-imports/{iid}/license-review", json={**lic, "confirmed": True})).status_code == 403
        ok = await c.post(f"{A}/external-imports/{iid}/license-review", json={**lic, "confirmed": True})
        assert ok.status_code == 200 and ok.json()["license_reviewed"] is True
        assert (await t.post(f"{A}/external-imports/{iid}/approve")).status_code == 403

        done = await c.post(f"{A}/external-imports/{iid}/approve")
        assert done.status_code == 200 and done.json()["status"] == "approved" and done.json()["reviewed_by"] == str(users.admin.id)
        assert (await c.get(f"{A}/external-imports/{iid}")).json()["approved_samples"] == 3
        assert (await c.post(f"{A}/external-imports/{iid}/approve")).status_code == 409  # final
        assert (await c.post(f"{A}/external-imports/{iid}/reject", json={"reason": "late"})).status_code == 409
        pool = (await c.get(f"{A}/approved?source=external&task=asr&page_size=100")).json()
        assert pool["total"] >= 3 and all(i["source"] == "external" and i["status"] == "approved" for i in pool["items"])
        # approving an import never creates a dataset or a dataset version by itself
        assert len((await c.get(f"{A}/datasets")).json()) == before


def hostile_zip(tmp: Path, kind: str) -> Path:
    p = tmp / f"{kind}.zip"
    ok = {"m.csv": b"audio,transcript\n"}
    if kind == "zip_slip":
        return build_zip(p, {**ok, "../../escape.txt": b"x"})
    if kind == "nested":
        return build_zip(p, {**ok, "inner.zip": b"PK"})
    if kind == "bomb":
        return build_zip(p, {**ok, "zeros.txt": b"\0" * (8 * 1024 * 1024)})
    if kind == "bad_ext":
        return build_zip(p, {**ok, "run.exe": b"MZ"})
    if kind == "symlink":
        import stat

        with zipfile.ZipFile(p, "w") as z:
            z.writestr("m.csv", "audio,transcript\n")
            info = zipfile.ZipInfo("link.txt")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "/etc/passwd")
        return p
    if kind == "not_a_zip":
        p.write_bytes(b"this is not a zip archive")
        return p
    raise AssertionError(kind)


@pytest.mark.parametrize("kind,code", [("zip_slip", "path_traversal"), ("nested", "nested_archive"), ("bomb", "compression_ratio"),
                                       ("bad_ext", "disallowed_extension"), ("symlink", "symlink"), ("not_a_zip", "bad_zip")])
async def test_ds2_hostile_packages_never_produce_data(db, users, tmp_path, kind, code) -> None:
    async with api(users.admin) as c:
        iid = (await create_import(c))["id"]
        r = await upload(c, iid, hostile_zip(tmp_path, kind))
        assert r.status_code == 200 and r.json()["status"] == "validation_failed", r.text
        assert r.json()["validation_error"].startswith(code), r.json()["validation_error"]
        assert (await c.post(f"{A}/external-imports/{iid}/approve")).status_code == 409
        assert (await c.post(f"{A}/external-imports/{iid}/license-review",
                             json={"licenseName": "L", "usageRights": "R", "confirmed": True})).status_code == 409
    assert not (tmp_path / "uploads" / "training" / "external" / iid).exists()  # partial extraction cleaned up
    assert not (tmp_path / "escape.txt").exists() and not (tmp_path.parent / "escape.txt").exists()
    n = (await db.execute(text("SELECT count(*) FROM external_dataset_records WHERE import_id=:i"), {"i": uuid.UUID(iid)})).scalar()
    assert n == 0


async def test_ds2_upload_limits_and_input_validation(db, users, tmp_path, _settings, monkeypatch) -> None:
    async with api(users.admin) as c, api(users.t1) as t:
        iid = (await create_import(c))["id"]
        monkeypatch.setattr(_settings, "max_upload_size_mb", 1)
        big = tmp_path / "big.zip"
        big.write_bytes(b"x" * (2 * 1024 * 1024))
        assert (await upload(c, iid, big)).status_code == 413
        assert (await c.get(f"{A}/external-imports/{iid}")).json()["status"] == "uploaded"  # still usable
        assert (await upload(c, iid, asr_zip(tmp_path, 1), name="data.tar")).status_code == 415
        assert (await upload(c, str(uuid.uuid4()), asr_zip(tmp_path, 1))).status_code == 404
        assert (await t.post(f"{A}/external-imports/{iid}/package", files={"file": ("a.zip", b"PK", "application/zip")})).status_code == 403
        monkeypatch.setattr(_settings, "max_upload_size_mb", 25)
        assert (await upload(c, iid, asr_zip(tmp_path, 1))).json()["status"] == "validated"
        assert (await c.get(f"{A}/external-imports/{uuid.uuid4()}")).status_code == 404
        assert (await c.get(f"{A}/external-imports?page_size=1000")).status_code == 422
        assert (await c.post(f"{A}/external-imports", json={"name": "", "provider": "p", "datasetVersion": "v",
                                                            "language": "en", "intendedTask": "asr"})).status_code == 422
        dn = f"dup-{uuid.uuid4().hex[:8]}"
        body = {"name": dn, "provider": "p", "datasetVersion": "v", "language": "en", "intendedTask": "asr"}
        dup = await c.post(f"{A}/external-imports", json=body)
        again = await c.post(f"{A}/external-imports", json=body)
        assert dup.status_code == 201 and again.status_code == 409  # unique (name, version): clean 409, no SQL leak
        assert "toàn vẹn" in again.text and "uq_external" not in again.text and "INSERT" not in again.text


async def test_ds2_reject_and_history(db, users, tmp_path) -> None:
    async with api(users.admin) as c:
        iid = (await create_import(c))["id"]
        await upload(c, iid, asr_zip(tmp_path, 1))
        assert (await c.post(f"{A}/external-imports/{iid}/reject", json={"reason": ""})).status_code == 422
        assert (await c.post(f"{A}/external-imports/{iid}/reject", json={})).status_code == 422
        r = await c.post(f"{A}/external-imports/{iid}/reject", json={"reason": "license unclear"})
        assert r.status_code == 200 and r.json()["status"] == "rejected" and r.json()["review_notes"] == "license unclear"
        assert (await c.post(f"{A}/external-imports/{iid}/approve")).status_code == 409
        det = (await c.get(f"{A}/external-imports/{iid}")).json()
        assert [e["event"] for e in det["timeline"]] == ["created", "rejected"]
        listed = (await c.get(f"{A}/external-imports?status=rejected&page_size=100")).json()
        assert any(i["id"] == iid for i in listed["items"]) and all(i["status"] == "rejected" for i in listed["items"])
        assert (await c.get(f"{A}/overview")).json()["external_imports_by_status"]["rejected"] >= 1


# =============================== DS-3: Teacher Training Tasks over HTTP ===============================


def task_body(**kw):
    b = {"title": "Read it", "instructions": "Read aloud", "taskKind": "sentence", "language": "en",
         "trainingTaskType": "speaking_scoring", "requiredRecordings": 2, "referenceText": "She sells sea shells."}
    b.update(kw)
    return b


def wav_bytes(tmp: Path) -> bytes:
    return unique_wav(tmp, f"r-{uuid.uuid4().hex[:6]}.wav").read_bytes()


async def rec(c, task_id, data: bytes, name="r.wav"):
    return await c.post(f"{T}/tasks/{task_id}/recordings", files={"audio": (name, data, "audio/wav")})


async def published_task(admin_c, teachers, **kw):
    r = await admin_c.post(f"{A}/teacher-tasks", json=task_body(**kw))
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    assert (await admin_c.post(f"{A}/teacher-tasks/{tid}/assign", json={"teacherIds": [str(t.id) for t in teachers], "groupLabel": "G1"})).status_code == 200
    assert (await admin_c.post(f"{A}/teacher-tasks/{tid}/publish")).status_code == 200
    return tid


async def test_ds3_task_lifecycle_isolation_limits_and_audio_access(db, users, tmp_path) -> None:
    async with api(users.admin) as ad, api(users.t1) as t1, api(users.t2) as t2, api() as anon:
        r = await ad.post(f"{A}/teacher-tasks", json=task_body(referenceText=None))
        assert r.status_code == 422  # a sentence task needs the required text
        assert (await ad.post(f"{A}/teacher-tasks", json=task_body(requiredRecordings=0))).status_code == 422
        assert (await ad.post(f"{A}/teacher-tasks", json=task_body(deadline=(datetime.now(UTC) - timedelta(hours=1)).isoformat()))).status_code == 422
        draft = (await ad.post(f"{A}/teacher-tasks", json=task_body())).json()["id"]
        assert (await ad.post(f"{A}/teacher-tasks/{draft}/publish")).status_code == 409  # nobody assigned yet
        assert (await ad.post(f"{A}/teacher-tasks/{draft}/assign", json={"teacherIds": [str(uuid.uuid4())]})).status_code == 422
        assert (await ad.post(f"{A}/teacher-tasks/{draft}/assign", json={"teacherIds": [str(users.s1.id)]})).status_code == 422  # a student cannot be assigned

        tid = await published_task(ad, [users.t1])
        # isolation: t1 sees it; t2 (unassigned) does not, cannot read it, cannot record to it
        assert [x["task_id"] for x in (await t1.get(f"{T}/tasks")).json()] == [tid]
        assert (await t2.get(f"{T}/tasks")).json() == []
        assert (await t2.get(f"{T}/tasks/{tid}")).status_code == 404
        assert (await rec(t2, tid, wav_bytes(tmp_path))).status_code == 404
        assert (await t1.get(f"{T}/tasks/{tid}")).json()["required_recordings"] == 2

        # recording validation
        assert (await rec(t1, tid, wav_bytes(tmp_path), name="r.exe")).status_code == 415
        assert (await rec(t1, tid, b"", name="r.wav")).status_code == 422
        assert (await rec(t1, tid, b"definitely not audio" * 100, name="r.wav")).status_code == 422
        ok = await rec(t1, tid, wav_bytes(tmp_path))
        assert ok.status_code == 201 and ok.json()["recording_no"] == 1
        sample_id = ok.json()["sample_id"]
        assert (await rec(t1, tid, wav_bytes(tmp_path))).status_code == 201
        assert (await rec(t1, tid, wav_bytes(tmp_path))).status_code == 409  # limit of 2 reached (service + DB)
        detail = (await t1.get(f"{T}/tasks/{tid}")).json()
        assert [r["recording_no"] for r in detail["recordings"]] == [1, 2] and detail["recordings"][0]["status"] == "pending_teacher_review"

        # audio: owner teacher + admin may listen; another teacher / anonymous may not
        a1 = await t1.get(f"{T}/samples/{sample_id}/audio")
        assert a1.status_code == 200 and a1.headers["content-type"] == "audio/wav" and a1.headers["cache-control"] == "no-store"
        assert a1.content[:4] == b"RIFF"
        assert (await ad.get(f"{A}/samples/{sample_id}/audio")).status_code == 200
        assert (await t2.get(f"{T}/samples/{sample_id}/audio")).status_code == 404
        assert (await t2.get(f"{T}/samples/{sample_id}")).status_code == 404
        assert (await anon.get(f"{T}/samples/{sample_id}/audio")).status_code == 401
        # progress as seen by the admin; source type stays TEACHER
        prog = (await ad.get(f"{A}/teacher-tasks/{tid}/progress")).json()["teachers"][0]
        assert prog["recorded"] == 2 and prog["complete"] is True and prog["pending_teacher_review"] == 2
        assert (await ad.get(f"{A}/samples/{sample_id}")).json()["source"] == "teacher"
        # withdrawn teachers lose access
        assert (await ad.post(f"{A}/teacher-tasks/{tid}/withdraw", json={"teacherId": str(users.t1.id)})).status_code == 200
        assert (await t1.get(f"{T}/tasks/{tid}")).status_code == 404


async def test_ds3_limits_deadline_and_size(db, users, tmp_path, _settings, monkeypatch) -> None:
    async with api(users.admin) as ad, api(users.t1) as t1:
        tid = await published_task(ad, [users.t1], requiredRecordings=5)
        monkeypatch.setattr(_settings, "max_audio_upload_size_mb", 1)
        assert (await rec(t1, tid, b"x" * (1024 * 1024 + 10))).status_code == 413
        monkeypatch.setattr(_settings, "max_audio_upload_size_mb", 15)
        soon = await published_task(ad, [users.t1], deadline=(datetime.now(UTC) + timedelta(seconds=2)).isoformat())
        assert (await rec(t1, soon, wav_bytes(tmp_path))).status_code == 201
        await asyncio.sleep(2.5)
        late = await rec(t1, soon, wav_bytes(tmp_path))
        assert late.status_code == 409 and "deadline" in late.text.lower()
        assert (await ad.post(f"{A}/teacher-tasks/{tid}/close")).status_code == 200
        closed = await rec(t1, tid, wav_bytes(tmp_path))
        assert closed.status_code == 409
        assert (await ad.post(f"{A}/teacher-tasks/{tid}/cancel")).status_code == 409  # closed is final
        assert (await ad.post(f"{A}/teacher-tasks/{tid}/explode")).status_code == 404  # unknown action


# ===================== Review (blind scoring), approval and dataset versioning over HTTP =====================


async def test_review_blind_scoring_approval_and_dataset_over_http(db, users, tmp_path) -> None:
    async with api(users.admin) as ad, api(users.t1) as t1:
        tid = await published_task(ad, [users.t1], requiredRecordings=3)
        sid = (await rec(t1, tid, wav_bytes(tmp_path))).json()["sample_id"]
        view = (await t1.get(f"{T}/samples/{sid}")).json()
        assert view["ai_evaluation_locked"] is True and view["ai_evaluation"] is None and view["source"] == "teacher"
        assert "owner_user_id" not in view  # a teacher never receives identities
        # cannot submit before transcript review + independent scores
        assert (await t1.post(f"{T}/samples/{sid}/submit")).status_code == 409
        assert (await t1.post(f"{T}/samples/{sid}/reveal-ai")).status_code == 409  # blind: score first
        bad = await t1.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "x", "scores": {"content": 99}, "independent": True})
        assert bad.status_code == 422  # out-of-range score: a clean input error, never a 500
        r = await t1.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "she sells sea shells", "scores": SCORES, "independent": True})
        assert r.status_code == 201 and r.json()["independent"] is True
        assert (await t1.post(f"{T}/samples/{sid}/annotations", json={"kind": "note", "payload": {"text": "clear voice"}})).status_code == 201
        assert (await t1.post(f"{T}/samples/{sid}/annotations", json={"kind": "bogus", "payload": {}})).status_code == 422
        assert (await t1.post(f"{T}/samples/{sid}/reveal-ai")).status_code == 200  # allowed now
        late = await t1.post(f"{T}/samples/{sid}/revisions", json={"scores": SCORES, "independent": True})
        assert late.status_code == 409  # an 'independent' score after seeing the AI result is refused
        mine = (await t1.get(f"{T}/samples/{sid}")).json()
        assert len(mine["revisions"]) == 1 and mine["revisions"][0]["scores"] == SCORES and mine["revisions"][0]["author"] == "me"

        assert (await t1.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})).status_code == 403  # teachers cannot approve
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})).status_code == 409  # not submitted yet
        sub = await t1.post(f"{T}/samples/{sid}/submit")
        assert sub.status_code == 200 and sub.json()["status"] == "pending_admin"
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "rejected"})).status_code == 422  # reason required
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})).json()["status"] == "approved"
        pool = (await ad.get(f"{A}/approved?source=teacher&task=speaking_scoring&page_size=100")).json()
        assert sid in [i["id"] for i in pool["items"]]

        # dataset versioning (explicit Admin actions only)
        d = await ad.post(f"{A}/datasets", json={"name": f"ds-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})
        assert d.status_code == 201
        v = (await ad.post(f"{A}/datasets/{d.json()['id']}/versions")).json()
        # Master 4.2 (owner decision, D9 BLOCKED): a teacher recording has no trustworthy CAPTURE timestamp, so it is excluded from training - even though it is approved,
        # consented and registered after the policy approval. (Locking / hashing / duplicate handling are covered with student and external samples elsewhere.)
        added = (await ad.post(f"{A}/dataset-versions/{v['id']}/members", json={"sampleIds": [sid, str(uuid.uuid4())]})).json()
        assert added["added"] == 0 and sorted(r["code"] for r in added["refused"]) == ["not_found", "teacher_capture_time_unknown"]
        assert (await ad.post(f"{A}/dataset-versions/{v['id']}/lock", json={"seed": 7, "train": 1.0, "validation": 0, "test": 0})).status_code == 409  # nothing to lock
        # leakage guard: an excluded recording cannot join a later version
        sid2 = (await rec(t1, tid, wav_bytes(tmp_path))).json()["sample_id"]
        await t1.post(f"{T}/samples/{sid2}/revisions", json={"correctedTranscript": "x", "scores": SCORES, "independent": True})
        await t1.post(f"{T}/samples/{sid2}/submit")
        await ad.post(f"{A}/samples/{sid2}/decision", json={"decision": "approved", "reason": "test approval"})
        assert (await ad.post(f"{A}/exclusions", json={"kind": "sample_id", "value": sid2, "reason": "official benchmark"})).status_code == 201
        v2 = (await ad.post(f"{A}/datasets/{d.json()['id']}/versions")).json()
        leak = (await ad.post(f"{A}/dataset-versions/{v2['id']}/members", json={"sampleIds": [sid2]})).json()
        assert leak["added"] == 0 and leak["refused"][0]["code"] == "benchmark_leakage"
        assert any(e["value"] == sid2 for e in (await ad.get(f"{A}/exclusions")).json())


# =============================== Student consent, claims and blind scoring over HTTP ===============================


async def queue_entries(c) -> list[dict]:
    out, offset = [], 0
    while True:
        page = (await c.get(f"{T}/student-queue?limit=100&offset={offset}")).json()
        out += page
        if len(page) < 100:
            return out
        offset += 100


async def queue_ids(c) -> set[str]:
    return {e["sample_id"] for e in await queue_entries(c)}


async def in_queue(c, sid: str) -> bool:
    return sid in await queue_ids(c)


def submission(db, user, *, status=SpeakingSubmissionStatus.COMPLETED, transcript="hello this is my answer", tmp: Path = None):
    sid = uuid.uuid4()
    rel = f"speaking/{user.id}/{sid}/original.wav"
    path = Path(config.get_settings().upload_dir) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    u = sid.int
    sine_wav(path, 0.6, 330 + u % 900, amp=6000 + (u >> 20) % 3000, jitter=(u >> 40) % 1600)
    row = SpeakingSubmission(id=sid, user_id=user.id, topic="Introduce yourself", audio_file_path=rel, status=status,
                             submitted_at=datetime.now(UTC), transcript_text=transcript if status == SpeakingSubmissionStatus.COMPLETED else None,
                             evaluation={"overallScore": 71.5, "model": "baseline"} if status == SpeakingSubmissionStatus.COMPLETED else None)
    db.add(row)
    return row


async def test_student_consent_claims_blind_scoring_and_withdrawal(db, users, tmp_path, _settings, monkeypatch) -> None:
    good = submission(db, users.s1)
    legacy = submission(db, users.s1)  # a historical recording: its owner never consents
    failed = submission(db, users.s1, status=SpeakingSubmissionStatus.FAILED)
    await db.commit()
    gid, lid, fid = good.id, legacy.id, failed.id
    async with api(users.s1) as s1, api(users.s2) as s2, api(users.t1) as t1, api(users.t2) as t2, api(users.admin) as ad:
        st = (await s1.get(f"{S}/{gid}/training-consent")).json()
        assert st["eligible"] is True and st["consent"] == "none" and st["policy"]["approved_for_use"] is True and st["eligibility"]["can_consent"] is True
        assert (await s2.get(f"{S}/{gid}/training-consent")).status_code == 404  # not yours == not found
        for c in (t1, ad):
            assert (await c.get(f"{S}/{gid}/training-consent")).status_code == 403
        cj = await ch.consent_json(db)   # the not-yet-approved state is covered by test_consent_governance_pg.py
        assert (await s1.put(f"{S}/{gid}/training-consent", json={**cj, "acknowledged": False})).status_code == 422
        assert (await s1.put(f"{S}/{gid}/training-consent", json={**cj, "policyVersion": "old"})).status_code == 422
        assert (await s2.put(f"{S}/{gid}/training-consent", json=cj)).status_code == 404
        assert (await s1.put(f"{S}/{fid}/training-consent", json=cj)).status_code == 409  # not eligible
        pending_before = await queue_ids(t1)

        g = await s1.put(f"{S}/{gid}/training-consent", json=cj)
        assert g.status_code == 200 and g.json()["consent"] == "granted" and g.json()["sample_status"] == "pending_teacher_review"

        # the queue is anonymised metadata for THIS consented recording only; the legacy one never appears
        sid = (await db.execute(text("SELECT id::text FROM training_samples WHERE source_record_id=:i"), {"i": gid})).scalar()
        assert sid and sid not in pending_before and await in_queue(t1, sid)
        entry = next(e for e in await queue_entries(t1) if e["sample_id"] == sid)
        assert {"sample_id", "task", "language", "created_at", "capture_status", "speaker_verification"} <= set(entry)   # the contract keys the Teacher UI needs
        assert not [k for k in entry if any(b in k for b in ("audio", "transcript", "evaluation", "score", "owner", "user", "email", "name"))]   # metadata only: no content, no identity (additive neutral keys are allowed)
        assert (await t1.get(f"{T}/samples/{sid}")).status_code == 404  # visible in the queue != readable: must claim first
        assert (await t1.get(f"{T}/samples/{sid}/audio")).status_code == 404
        assert (await t1.post(f"{T}/student-queue/{uuid.uuid4()}/claim")).status_code == 404
        n_legacy = (await db.execute(text("SELECT count(*) FROM training_samples WHERE source_record_id=:i"), {"i": lid})).scalar()
        assert n_legacy == 0

        assert (await t1.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        assert (await t2.post(f"{T}/student-queue/{sid}/claim")).status_code == 409  # already claimed
        assert not await in_queue(t2, sid) and not await in_queue(t1, sid)  # gone from every queue
        assert (await t2.get(f"{T}/samples/{sid}")).status_code == 404 and (await t2.get(f"{T}/samples/{sid}/audio")).status_code == 404
        mine = await t1.get(f"{T}/samples/{sid}")
        view = mine.json()
        assert mine.status_code == 200 and view["source"] == "student" and view["consent"]["status"] == "granted"
        assert "owner_user_id" not in view and str(users.s1.id) not in mine.text  # the student stays anonymous to the teacher
        assert view["ai_evaluation_locked"] is True and view["ai_evaluation"] is None
        assert (await t1.get(f"{T}/samples/{sid}/audio")).status_code == 200
        assert [c["sample_id"] for c in (await t1.get(f"{T}/claims")).json()] == [sid]

        # blind scoring on a sample that DOES carry an AI evaluation
        assert (await t1.post(f"{T}/samples/{sid}/reveal-ai")).status_code == 409
        assert (await t1.post(f"{T}/samples/{sid}/submit")).status_code == 409
        await t1.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "hello this is my answer", "scores": SCORES, "independent": True})
        revealed = (await t1.post(f"{T}/samples/{sid}/reveal-ai")).json()
        assert revealed["ai_evaluation"] == {"overallScore": 71.5, "model": "baseline"}
        assert (await t1.get(f"{T}/samples/{sid}")).json()["ai_evaluation_locked"] is False
        assert (await t1.post(f"{T}/samples/{sid}/revisions", json={"scores": SCORES, "independent": True})).status_code == 409
        first = (await t1.post(f"{T}/samples/{sid}/submit")).json()
        assert first["status"] == "pending_teacher_review" and first["gold"]["stage"] == "awaiting_second_review"      # Round 14 (decision B)
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "one review"})).status_code == 409   # one review is never enough
        assert (await t1.post(f"{T}/student-queue/{sid}/claim")).status_code == 409                                    # the same Teacher cannot be the second reviewer
        import gold_helpers as gh

        await gh.ensure_gold_criteria(db, users.admin)
        assert (await gh.second_review_http(t2, T, sid, transcript="hello this is my answer"))["status"] == "pending_admin"
        approved = await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})
        assert approved.json()["status"] == "approved"
        # the teacher's score never replaced the AI evaluation: the stored original is untouched
        row = await db.get(TrainingSample, uuid.UUID(sid), populate_existing=True)
        assert row.ai_evaluation == {"overallScore": 71.5, "model": "baseline"} and row.original_transcript == "hello this is my answer"
        adm = (await ad.get(f"{A}/samples/{sid}")).json()
        assert "owner_user_id" not in adm and "source_group" not in adm and adm["student_ref"].startswith("S-") and str(users.s1.id) not in str(adm) and adm["ai_evaluation"] and adm["revisions"][0]["scores"] == SCORES

        # withdrawal: the sample leaves every pool and its audio becomes unavailable to everyone
        w = (await s1.delete(f"{S}/{gid}/training-consent")).json()
        assert w["consent"] == "withdrawn" and w["sample_status"] == "withdrawn"
        assert (await t1.get(f"{T}/samples/{sid}/audio")).status_code == 404
        assert (await ad.get(f"{A}/samples/{sid}/audio")).status_code == 404
        assert (await ad.get(f"{A}/samples/{sid}")).json()["status"] == "withdrawn"  # metadata/audit remain
        assert sid not in [i["id"] for i in (await ad.get(f"{A}/approved?page_size=100")).json()["items"]]
        # it cannot be offered again, and a stranger's withdrawal attempt is a plain 404
        assert (await s1.put(f"{S}/{gid}/training-consent", json=cj)).status_code == 409
        assert (await s2.delete(f"{S}/{gid}/training-consent")).status_code == 404
        d = (await ad.post(f"{A}/datasets", json={"name": f"wd-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
        v = (await ad.post(f"{A}/datasets/{d['id']}/versions")).json()
        out = (await ad.post(f"{A}/dataset-versions/{v['id']}/members", json={"sampleIds": [sid]})).json()
        assert out["added"] == 0 and out["refused"][0]["code"] == "sample_not_approved"


async def test_claim_limit_release_and_admin_override(db, users, tmp_path, _settings, monkeypatch) -> None:
    subs = [submission(db, users.s2) for _ in range(3)]
    await db.commit()
    cj = await ch.consent_json(db)
    async with api(users.s2) as s2, api(users.t1) as t1, api(users.t2) as t2, api(users.admin) as ad:
        for s in subs:
            assert (await s2.put(f"{S}/{s.id}/training-consent", json=cj)).status_code == 200
        queue = await queue_ids(t1)
        mine = [r[0] for r in (await db.execute(text("SELECT id::text FROM training_samples WHERE source_record_id = ANY(:ids)"),
                                                {"ids": [s.id for s in subs]})).all()]
        assert set(mine) <= queue
        assert (await t1.post(f"{T}/student-queue/{mine[0]}/claim")).status_code == 201
        assert (await t1.post(f"{T}/samples/{mine[0]}/release")).status_code == 200
        assert (await t1.get(f"{T}/samples/{mine[0]}")).status_code == 404  # released: no more access
        assert (await t1.post(f"{T}/samples/{mine[0]}/release")).status_code == 404
        assert (await t2.post(f"{T}/student-queue/{mine[0]}/claim")).status_code == 201  # now claimable by someone else
        assert (await t1.post(f"{T}/samples/{mine[0]}/release")).status_code == 404  # t1 cannot release t2's claim
        assert (await ad.post(f"{A}/samples/{mine[0]}/release-claim")).status_code == 200  # an Admin can
        assert (await t2.get(f"{T}/samples/{mine[0]}")).status_code == 404


async def test_needs_correction_can_be_reopened_and_resubmitted(db, users, tmp_path) -> None:
    async with api(users.admin) as ad, api(users.t1) as t1, api(users.t2) as t2:
        tid = await published_task(ad, [users.t1, users.t2], requiredRecordings=2)
        sid = (await rec(t1, tid, wav_bytes(tmp_path))).json()["sample_id"]
        assert (await t1.post(f"{T}/samples/{sid}/resume")).status_code == 409  # nothing to reopen yet
        await t1.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "first try", "scores": SCORES, "independent": True})
        await t1.post(f"{T}/samples/{sid}/submit")
        sent_back = await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "needs_correction", "reason": "transcript misses a word"})
        assert sent_back.json()["status"] == "needs_correction"
        assert (await t1.post(f"{T}/samples/{sid}/submit")).status_code == 409  # cannot resubmit without reopening
        assert (await t2.post(f"{T}/samples/{sid}/resume")).status_code == 404  # another teacher cannot touch it
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})).status_code == 409
        r = await t1.post(f"{T}/samples/{sid}/resume")
        assert r.status_code == 200 and r.json()["status"] == "pending_teacher_review"
        await t1.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "first try, corrected", "comment": "fixed"})
        assert (await t1.post(f"{T}/samples/{sid}/submit")).json()["status"] == "pending_admin"
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})).json()["status"] == "approved"
        view = (await ad.get(f"{A}/samples/{sid}")).json()
        assert [rv["corrected_transcript"] for rv in view["revisions"]] == ["first try", "first try, corrected"]  # history kept
        assert [r["decision"] for r in view["reviews"]] == ["submitted", "needs_correction", "submitted", "approved"]
