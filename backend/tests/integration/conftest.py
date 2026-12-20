"""Shared fixtures for the scratch-PostgreSQL integration tests (DS-2 / DS-3 / Registry admin).

Those tests are SKIPPED unless TLEARN_SCRATCH_DB_TEST=1 and DATABASE_URL contains 'scratch'; they
commit rows that the append-only triggers forbid deleting, so they must never touch the live DB.
(`test_registry_pg.py` / `test_training_data_pg.py` predate this file and keep their own fixtures.)
"""

import contextlib
import hashlib
import math
import os
import struct
import uuid
import wave
import zipfile
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.enums import UserRole
from app.models.user import User

SCRATCH = os.environ.get("TLEARN_SCRATCH_DB_TEST") == "1"


@pytest.fixture(autouse=True)
def _scratch_adult_verification(monkeypatch):
    """SCRATCH tests only (Round 14, owner decision D): synthetic test accounts may be attested with the method `synthetic_test_only`, and STUDENT accounts may be attested so the student
    pipeline can be exercised. Both settings are OFF everywhere else; the tests of the defaults switch them back off explicitly."""
    s = get_settings()
    monkeypatch.setattr(s, "adult_verification_student_accounts_enabled", True)
    monkeypatch.setattr(s, "adult_verification_allow_synthetic", True)


@pytest.fixture
async def db_engine():
    if not SCRATCH:
        pytest.skip("scratch-DB test (set TLEARN_SCRATCH_DB_TEST=1 and a scratch DATABASE_URL)")
    settings = get_settings()
    assert settings.database_url and "scratch" in settings.database_url, "refusing to run on a non-scratch DB"
    engine = create_async_engine(settings.sqlalchemy_database_url)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db(db_engine):
    async with async_sessionmaker(db_engine, expire_on_commit=False)() as session:
        yield session


@pytest.fixture
def make_user(db):
    async def _make(role: UserRole, *, active: bool = True, labeling: bool = True) -> User:
        u = User(email=f"{role.value}-{uuid.uuid4().hex[:8]}@example.com", hashed_password=hash_password("pw-scratch-1"),
                 full_name=role.value, role=role, is_active=active)
        db.add(u)
        await db.commit()
        if labeling and role == UserRole.TEACHER:   # E2E (2026-12-09): a Teacher joins the labelling programme through the real service; tests of "not joined" pass labeling=False
            import consent_helpers

            await consent_helpers.grant_labeling(db, u)
        return u

    return _make


def sine_wav(path: Path, seconds: float = 0.6, freq: float = 440.0, rate: int = 16000, *, amp: int = 8000, jitter: int = 0) -> Path:
    n = int(rate * seconds) + jitter
    frames = b"".join(struct.pack("<h", int(amp * math.sin(2 * math.pi * freq * i / rate))) for i in range(n))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return path


def build_zip(zip_path: Path, files: dict[str, bytes | Path]) -> Path:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data.read_bytes() if isinstance(data, Path) else data)
    return zip_path


def unique_wav(tmp: Path, name: str) -> Path:
    """A valid WAV whose hash is unique across runs even on a reused scratch DB (frequency, length and
    amplitude are all drawn from a fresh uuid, ~10^10 combinations)."""
    u = uuid.uuid4().int
    return sine_wav(tmp / name, 0.5, 300 + u % 2000, amp=6000 + (u >> 20) % 3000, jitter=(u >> 40) % 1600)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


async def real_passed_run(db, version_id) -> uuid.UUID:
    """GENUINE approval evidence for a registry version: a locked dataset version + a completed, digest-verified PASS evaluation run bound to this
    version's exact fingerprint and artifact digest. Since the Day-5 remediation (M-1) the database rejects invented run ids, so tests that walk a
    version through EVALUATING -> EVALUATION_PASSED must create real evidence first."""
    from sqlalchemy import text

    row = (await db.execute(text("select fingerprint, coalesce(artifact_digest, artifact_sha256) from ai_model_versions where id=:v"), {"v": version_id})).one()
    assert row[1], "a version that will carry approval evidence must have a registered artifact digest"
    ds, dv, run = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await db.execute(text("insert into ai_datasets (id,name,task,kind) values (:i,:n,'speaking_rubric_scoring','synthetic_silver')"), {"i": ds, "n": f"ev-{ds.hex}"})
    await db.execute(text("insert into ai_dataset_versions (id,dataset_id,version_no,status) values (:i,:d,1,'draft')"), {"i": dv, "d": ds})
    await db.execute(text("update ai_dataset_versions set status='locked', seed=1, item_count=1, content_sha256=:h, locked_at=now() where id=:i"), {"i": dv, "h": "a" * 64})
    await db.execute(text("insert into ai_evaluation_runs (id,model_version_id,subject_ref,subject_digest,dataset_version_id,split,eval_config,eval_config_sha256,label_kind,model_fingerprint) "
                          "values (:r,:v,'ollama:test',:d,:dv,'val','{}'::jsonb,:h,'silver',:f)"), {"r": run, "v": version_id, "d": row[1], "dv": dv, "h": "b" * 64, "f": row[0]})
    await db.execute(text("update ai_evaluation_runs set status='completed', verdict='pass', artifact_digest_verified=true, metrics='{}'::jsonb, item_count=1, finished_at=now() where id=:r"), {"r": run})
    await db.commit()
    return run


@contextlib.asynccontextmanager
async def only_these_queued_rows(db, table: str, keep_ids):
    """Test isolation for runner queues (`claim_next` takes the OLDEST eligible row of a GLOBAL queue). A long-lived scratch database can hold queued rows left behind by earlier runs; this
    parks every OTHER queued row (next_attempt_at pushed 30 days ahead) for the duration of the block and RESTORES each one exactly (including NULL) afterwards. Nothing is deleted,
    nothing else is modified, and the rows of the test itself are untouched. `table` is a fixed literal chosen by the test, never user input."""
    from sqlalchemy import text

    assert table in ("ai_training_resume_requests", "ai_evaluation_requests"), table
    keep = [str(k) for k in keep_ids]
    rows = (await db.execute(text(f"select id, next_attempt_at from {table} where status = 'queued' and id <> all(cast(:k as uuid[]))"), {"k": keep})).all()
    if rows:
        await db.execute(text(f"update {table} set next_attempt_at = now() + interval '30 days' where id = any(cast(:ids as uuid[]))"), {"ids": [str(r[0]) for r in rows]})
        await db.commit()
    try:
        yield len(rows)
    finally:
        for rid, when in rows:
            await db.execute(text(f"update {table} set next_attempt_at = :w where id = :i and status = 'queued'"), {"w": when, "i": rid})
        if rows:
            await db.commit()
