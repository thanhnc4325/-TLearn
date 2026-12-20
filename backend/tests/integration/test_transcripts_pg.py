"""Stage 3.1 / task D: original, machine and teacher-corrected transcripts live apart and are never
overwritten (scratch PostgreSQL, synthetic data; no ASR engine is run)."""

import uuid

import pytest

import consent_helpers as ch
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

import test_training_api_pg as base
from test_training_api_pg import A, T, api, published_task, rec, wav_bytes
from app.models.enums import UserRole
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(base.config.get_settings(), "upload_dir", str(tmp_path / "uploads"))


async def test_three_transcript_layers_stay_separate_and_nothing_is_overwritten(db, make_user, tmp_path) -> None:
    admin, t1 = await make_user(UserRole.ADMIN), await make_user(UserRole.TEACHER)
    await ch.grant_staff_consent(db, t1, admin=admin)   # Master 4.2 (D10): staff consent is required for a teacher-task recording
    async with api(admin) as ad, api(t1) as c:
        tid = await published_task(ad, [t1], requiredRecordings=1)
        sid = (await rec(c, tid, wav_bytes(tmp_path))).json()["sample_id"]
        view = (await c.get(f"{T}/samples/{sid}")).json()
        assert view["original_transcript"] is None and view["machine_transcripts"] == [] and view["revisions"] == []

        await svc.attach_machine_transcript(db, sample_id=uuid.UUID(sid), engine="vosk", engine_version="small-en-0.15",
                                            transcript="helo wold", words=[{"word": "helo"}])
        await svc.attach_machine_transcript(db, sample_id=uuid.UUID(sid), engine="vosk", engine_version="lgraph", transcript="hello world")
        await c.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "Hello, world.", "scores": SCORES, "independent": True})
        await c.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "Hello world.", "independent": True})

        view = (await c.get(f"{T}/samples/{sid}")).json()
        assert view["original_transcript"] is None  # still untouched
        assert [m["transcript"] for m in view["machine_transcripts"]] == ["helo wold", "hello world"]
        assert [r["corrected_transcript"] for r in view["revisions"]] == ["Hello, world.", "Hello world."]  # history kept
        assert (await ad.get(f"{A}/samples/{sid}")).json()["machine_transcripts"][0]["engine"] == "vosk"

    # the original can never be filled in or changed afterwards, the machine layer is append-only
    for sql in (f"UPDATE training_samples SET original_transcript='x' WHERE id='{sid}'",
                f"UPDATE training_machine_transcripts SET transcript='x' WHERE sample_id='{sid}'",
                f"DELETE FROM training_machine_transcripts WHERE sample_id='{sid}'",
                f"UPDATE training_sample_revisions SET corrected_transcript='x' WHERE sample_id='{sid}'",
                f"DELETE FROM training_sample_revisions WHERE sample_id='{sid}'"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql))
            await db.commit()
        await db.rollback()
    with pytest.raises(DBAPIError):  # one machine transcript per (engine, version)
        await svc.attach_machine_transcript(db, sample_id=uuid.UUID(sid), engine="vosk", engine_version="lgraph", transcript="again")
    with pytest.raises(DomainError):
        await svc.attach_machine_transcript(db, sample_id=uuid.UUID(sid), engine=" ", transcript="x")
