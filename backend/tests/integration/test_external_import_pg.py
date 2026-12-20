"""DS-2 External Dataset Import against a scratch PostgreSQL. All packages are synthetic and built
by the tests; no external dataset is downloaded and no real recording is used."""

import shutil
import subprocess
import uuid

import pytest
from conftest import SCRATCH, build_zip, sha, unique_wav
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.models.enums import ExternalImportStatus as IS
from app.models.enums import ExternalRecordStatus as RS
from app.models.enums import TrainingSampleStatus as S
from app.models.enums import TrainingSourceType, UserRole
from app.models.enums import TrainingTaskType as T
from app.models.external_import import ExternalDatasetImport, ExternalDatasetRecord
from app.models.training_data import TrainingSample
from app.services.training_data import external_import_service as ext
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
SCORES_CSV = "content,grammar,vocabulary,fluency"


@pytest.fixture
async def admin(make_user):
    return await make_user(UserRole.ADMIN)


async def new_import(db, admin, task=T.ASR, lang="en", name=None):
    return await ext.create_import(db, admin=admin, name=name or f"synthetic-{uuid.uuid4().hex[:8]}", provider="unit-test",
                                   dataset_version="v1", language=lang, intended_task=task)


def asr_package(tmp, n=3, csv_extra=""):
    files, rows = {}, ["audio,transcript,speaker_id"]
    for i in range(n):
        w = unique_wav(tmp, f"w{i}.wav")
        files[f"audio/u{i}.wav"] = w
        rows.append(f"audio/u{i}.wav,hello number {i},spk{i % 2}")
    files["metadata.csv"] = ("\n".join(rows) + "\n" + csv_extra).encode()
    return build_zip(tmp / f"pkg-{uuid.uuid4().hex[:6]}.zip", files)


async def ingest(db, admin, imp, pkg, tmp):
    return await ext.ingest_package(db, admin=admin, import_id=imp.id, package_path=pkg, storage_root=tmp / "store")


async def full_approve(db, admin, imp):
    await ext.review_license(db, admin=admin, import_id=imp.id, license_name="CC-BY-4.0 (synthetic)",
                             usage_rights="test only", legal_basis="synthetic data", confirmed=True)
    return await ext.approve_import(db, admin=admin, import_id=imp.id)


# --------------------------------------------------------------------------------------------------------


async def test_happy_path_asr_import_is_never_automatic(db, admin, tmp_path) -> None:
    imp = await new_import(db, admin)
    assert imp.status == IS.UPLOADED
    imp = await ingest(db, admin, imp, asr_package(tmp_path, 3), tmp_path)
    assert imp.status == IS.VALIDATED and imp.stats["records"] == {"total": 3, "valid": 3, "invalid": 0, "duplicate": 0}
    assert len(imp.package_sha256) == 64

    # validated is NOT approved: no training sample exists yet
    n = (await db.execute(text("SELECT count(*) FROM training_samples WHERE source_record_id IN (SELECT id FROM external_dataset_records WHERE import_id=:i)"), {"i": imp.id})).scalar()
    assert n == 0

    prev = await ext.preview(db, admin=admin, import_id=imp.id, limit=2)
    assert len(prev["records"]) == 2 and prev["import"]["license_reviewed"] is False

    with pytest.raises(DomainError) as e:  # cannot approve before the license review
        await ext.approve_import(db, admin=admin, import_id=imp.id)
    assert e.value.code == "license_review_required"
    with pytest.raises(DomainError):  # review needs deliberate confirmation + license fields
        await ext.review_license(db, admin=admin, import_id=imp.id, license_name="x", usage_rights="y", legal_basis=None, confirmed=False)
    with pytest.raises(DomainError):
        await ext.review_license(db, admin=admin, import_id=imp.id, license_name=" ", usage_rights="y", legal_basis=None, confirmed=True)

    imp = await full_approve(db, admin, imp)
    assert imp.status == IS.APPROVED and imp.reviewed_by == admin.id
    recs = (await db.execute(text("SELECT sample_id FROM external_dataset_records WHERE import_id=:i ORDER BY record_index"), {"i": imp.id})).all()
    assert all(r[0] for r in recs)
    s = await db.get(TrainingSample, recs[0][0])
    assert (s.source_type, s.status, s.task_type) == (TrainingSourceType.EXTERNAL, S.APPROVED, T.ASR)
    assert s.context["provenance"]["license"] == "CC-BY-4.0 (synthetic)" and s.owner_user_id is None
    assert s.source_group.startswith(f"external:{imp.id}:")  # split unit keeps a speaker/dataset together
    # approving twice is refused; the import is now final
    with pytest.raises(DomainError):
        await ext.approve_import(db, admin=admin, import_id=imp.id)
    iid = imp.id
    for stmt in ("UPDATE external_dataset_imports SET description='x' WHERE id=:i",
                 "DELETE FROM external_dataset_imports WHERE id=:i",
                 "UPDATE external_dataset_records SET transcript='tampered' WHERE import_id=:i",
                 "DELETE FROM external_dataset_files WHERE import_id=:i"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt), {"i": iid})
        await db.rollback()


async def test_db_refuses_auto_approval_and_license_less_approval(db, admin, tmp_path) -> None:
    imp = await new_import(db, admin)
    iid, aid = imp.id, admin.id
    with pytest.raises(DBAPIError):  # a new import cannot be created already approved
        await db.execute(text("INSERT INTO external_dataset_imports (id,name,provider,dataset_version,language,intended_task,status,created_by) "
                              "VALUES (gen_random_uuid(),'x','p','v','en','asr','approved',:u)"), {"u": aid})
    await db.rollback()
    for stmt in ("UPDATE external_dataset_imports SET status='approved' WHERE id=:i",  # skips validation
                 "UPDATE external_dataset_imports SET license_reviewed=true WHERE id=:i"):  # no license text
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt), {"i": iid})
        await db.rollback()
    await db.refresh(admin)
    imp = await ingest(db, admin, await db.get(ExternalDatasetImport, iid, populate_existing=True), asr_package(tmp_path, 1), tmp_path)
    with pytest.raises(DBAPIError):  # validated + no license review -> still cannot be approved in SQL
        await db.execute(text("UPDATE external_dataset_imports SET status='approved', reviewed_by=:u, reviewed_at=now() WHERE id=:i"),
                         {"i": iid, "u": aid})
    await db.rollback()


async def test_invalid_duplicate_and_orphan_records_are_reported(db, admin, make_user, tmp_path) -> None:
    w_a, w_b = unique_wav(tmp_path, "a.wav"), unique_wav(tmp_path, "b.wav")
    files = {
        "audio/a.wav": w_a, "audio/a_copy.wav": w_a,  # byte-identical -> duplicate
        "audio/b.wav": w_b, "audio/orphan.wav": unique_wav(tmp_path, "o.wav"),
        "audio/bad.wav": b"RIFF....not really a wav",
        "m.csv": ("audio,transcript,language\n"
                  "audio/a.wav,first,en\naudio/a_copy.wav,second,en\naudio/b.wav,,en\n"
                  "audio/missing.wav,third,en\naudio/b.wav,wrong lang,vi\naudio/bad.wav,corrupt,en\n").encode(),
    }
    imp = await new_import(db, admin)
    imp = await ingest(db, admin, imp, build_zip(tmp_path / "p.zip", files), tmp_path)
    assert imp.status == IS.VALIDATED
    assert imp.stats["records"] == {"total": 6, "valid": 1, "invalid": 4, "duplicate": 1}
    assert imp.stats["unreferenced_audio"] == ["audio/orphan.wav"] and imp.stats["files"]["invalid_audio"] == 1
    bad = await ext.preview(db, admin=admin, import_id=imp.id, status=RS.INVALID)
    msgs = " | ".join(m for r in bad["records"] for m in r["errors"])
    for needle in ("missing transcript", "not found in package", "differs from dataset language", "audio file invalid"):
        assert needle in msgs
    dup = await ext.preview(db, admin=admin, import_id=imp.id, status=RS.DUPLICATE)
    assert "duplicate of record #0" in dup["records"][0]["errors"][0]
    # only the VALID record becomes a sample on approval
    await full_approve(db, admin, imp)
    assert (await db.execute(text("SELECT count(*) FROM external_dataset_records WHERE import_id=:i AND sample_id IS NOT NULL"), {"i": imp.id})).scalar() == 1

    # a second package re-using an already-approved recording is a duplicate of existing training data
    imp2 = await new_import(db, admin)
    pkg2 = build_zip(tmp_path / "p2.zip", {"x.wav": w_a, "m.csv": b"audio,transcript\nx.wav,again\n"})
    imp2 = await ingest(db, admin, imp2, pkg2, tmp_path)
    assert imp2.status == IS.VALIDATION_FAILED and imp2.stats["records"]["duplicate"] == 1
    assert imp2.validation_error == "no valid records"
    with pytest.raises(DomainError):
        await full_approve(db, admin, imp2)


async def test_unsafe_archive_fails_validation_cleanly(db, admin, tmp_path) -> None:
    imp = await new_import(db, admin)
    pkg = build_zip(tmp_path / "evil.zip", {"../../evil.txt": b"x", "m.csv": b"audio,transcript\n"})
    out = await ingest(db, admin, imp, pkg, tmp_path)
    assert out.status == IS.VALIDATION_FAILED and out.validation_error.startswith("path_traversal")
    assert not (tmp_path / "store" / "external" / str(imp.id)).exists()  # partial extraction cleaned up
    assert not (tmp_path / "evil.txt").exists()
    with pytest.raises(DomainError):  # nothing to approve
        await ext.approve_import(db, admin=admin, import_id=imp.id)


async def test_bad_annotation_file_fails_validation(db, admin, tmp_path) -> None:
    imp = await new_import(db, admin)
    pkg = build_zip(tmp_path / "p.zip", {"a.wav": unique_wav(tmp_path, "a.wav"), "m.json": b"{broken"})
    out = await ingest(db, admin, imp, pkg, tmp_path)
    assert out.status == IS.VALIDATION_FAILED and "invalid JSON" in out.validation_error


async def test_formats_wav_flac_mp3_jsonl_txt_sidecar_and_manifest(db, admin, tmp_path) -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not available")
    def tone(name, codec, freq):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=0.6", "-ar", "16000",
                        "-c:a", codec, str(tmp_path / name)], check=True, capture_output=True)
        return tmp_path / name
    files = {
        "wavs/one.wav": unique_wav(tmp_path, "one.wav"), "flacs/two.flac": tone("two.flac", "flac", 523),
        "mp3s/three.mp3": tone("three.mp3", "libmp3lame", 659), "wavs/four.wav": unique_wav(tmp_path, "four.wav"),
        "wavs/one.txt": b"sidecar transcript for one",                       # sidecar for wavs/one.wav
        "manifest.jsonl": b'{"audio":"flacs/two.flac","transcript":"jsonl row"}\n{"audio":"mp3s/three.mp3","transcript":"mp3 row"}\n',
        "extra.txt": "wavs/four.wav\tmanifest line transcript\n".encode(),   # TXT manifest (tab separated)
    }
    imp = await ingest(db, admin, await new_import(db, admin), build_zip(tmp_path / "f.zip", files), tmp_path)
    assert imp.status == IS.VALIDATED and imp.stats["records"]["valid"] == 4, imp.stats
    assert imp.stats["files"]["invalid_audio"] == 0
    prev = await ext.preview(db, admin=admin, import_id=imp.id, limit=10)
    by_audio = {r["audio"]: r["transcript"] for r in prev["records"]}
    assert by_audio == {"flacs/two.flac": "jsonl row", "mp3s/three.mp3": "mp3 row", "wavs/four.wav": "manifest line transcript",
                        "wavs/one.wav": "sidecar transcript for one"}


async def test_directory_package_and_symlink_refusal(db, admin, tmp_path) -> None:
    d = tmp_path / "staged"
    (d / "a").mkdir(parents=True)
    unique_wav(d / "a", "x.wav")
    (d / "m.csv").write_text("audio,transcript\na/x.wav,from a directory\n")
    imp = await ingest(db, admin, await new_import(db, admin), d, tmp_path)
    assert imp.status == IS.VALIDATED and imp.stats["records"]["valid"] == 1
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "m.csv").write_text("audio,transcript\n")
    (bad / "bad.exe").write_bytes(b"MZ")
    imp2 = await ingest(db, admin, await new_import(db, admin), bad, tmp_path)
    assert imp2.status == IS.VALIDATION_FAILED and "disallowed_extension" in imp2.validation_error


async def test_scoring_import_feeds_the_approved_pool_and_a_dataset(db, admin, tmp_path) -> None:
    files = {"a.wav": unique_wav(tmp_path, "a.wav"), "b.wav": unique_wav(tmp_path, "b.wav"), "c.wav": unique_wav(tmp_path, "c.wav"),
             "m.csv": (f"audio,transcript,{SCORES_CSV},speaker_id\n"
                       "a.wav,good answer,30,20,15.5,10,s1\nb.wav,ok answer,25,18,12,9,s2\n"
                       "c.wav,no scores here,,,,,s3\n").encode()}
    imp = await new_import(db, admin, task=T.SPEAKING_SCORING)
    imp = await ingest(db, admin, imp, build_zip(tmp_path / "s.zip", files), tmp_path)
    assert imp.stats["records"]["valid"] == 2 and imp.stats["records"]["invalid"] == 1
    imp = await full_approve(db, admin, imp)
    rows = (await db.execute(text("SELECT sample_id FROM external_dataset_records WHERE import_id=:i AND sample_id IS NOT NULL"), {"i": imp.id})).all()
    sid = rows[0][0]
    assert (await db.execute(text("SELECT count(*) FROM training_sample_scores s JOIN training_sample_revisions r ON r.id=s.revision_id WHERE r.sample_id=:s"), {"s": sid})).scalar() == 4
    # approved external samples are usable in a speaking-scoring dataset version (3 splits need 3 groups; use train-only)
    ds = await svc.create_dataset(db, admin=admin, name=f"ext-sc-{uuid.uuid4().hex[:6]}", task_type=T.SPEAKING_SCORING)
    v = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    for (s,) in rows:
        await svc.add_member(db, admin=admin, version_id=v.id, sample_id=s)
    locked = await svc.lock_version(db, admin=admin, version_id=v.id, seed=5, ratios={"train": 1.0})
    assert locked.member_count == 2 and len(locked.content_sha256) == 64
    # an ASR-approved external sample is NOT valid for this scoring dataset (task mismatch)
    asr = await ingest(db, admin, await new_import(db, admin), asr_package(tmp_path, 1), tmp_path)
    await full_approve(db, admin, asr)
    asr_sample = (await db.execute(text("SELECT sample_id FROM external_dataset_records WHERE import_id=:i"), {"i": asr.id})).scalar()
    v2 = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    with pytest.raises(DomainError) as e:
        await svc.add_member(db, admin=admin, version_id=v2.id, sample_id=asr_sample)
    assert e.value.code == "task_mismatch"


async def test_approval_is_atomic(db, admin, tmp_path, monkeypatch) -> None:
    files = {"a.wav": unique_wav(tmp_path, "a.wav"), "b.wav": unique_wav(tmp_path, "b.wav"),
             "m.csv": (f"audio,transcript,{SCORES_CSV}\na.wav,x,30,20,15,10\nb.wav,y,30,20,15,10\n").encode()}
    imp = await new_import(db, admin, task=T.SPEAKING_SCORING)
    imp = await ingest(db, admin, imp, build_zip(tmp_path / "s.zip", files), tmp_path)
    await ext.review_license(db, admin=admin, import_id=imp.id, license_name="L", usage_rights="R", legal_basis=None, confirmed=True)
    iid = imp.id
    calls = {"n": 0}
    real = ext.rubric.validate_scores

    def flaky(scores):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated failure on the second record")
        return real(scores)

    monkeypatch.setattr(ext.rubric, "validate_scores", flaky)
    with pytest.raises(RuntimeError):
        await ext.approve_import(db, admin=admin, import_id=iid)
    monkeypatch.setattr(ext.rubric, "validate_scores", real)
    await db.rollback()
    await db.refresh(admin)  # the test's own rollback expires the caller's objects again
    row = await db.get(ExternalDatasetImport, iid, populate_existing=True)
    assert row.status == IS.VALIDATED  # nothing half-approved
    assert (await db.execute(text("SELECT count(*) FROM external_dataset_records WHERE import_id=:i AND sample_id IS NOT NULL"), {"i": iid})).scalar() == 0
    assert (await db.execute(text("SELECT count(*) FROM training_samples WHERE context->'provenance'->>'import_id' = :i"), {"i": str(iid)})).scalar() == 0
    await ext.approve_import(db, admin=admin, import_id=iid)  # and a clean retry succeeds
    assert (await db.get(ExternalDatasetImport, iid, populate_existing=True)).status == IS.APPROVED


async def test_reject_requires_reason_and_is_final(db, admin, make_user, tmp_path) -> None:
    teacher = await make_user(UserRole.TEACHER)
    imp = await ingest(db, admin, await new_import(db, admin), asr_package(tmp_path, 1), tmp_path)
    with pytest.raises(DomainError):
        await ext.reject_import(db, admin=teacher, import_id=imp.id, reason="x")  # not an admin
    with pytest.raises(DomainError):
        await ext.reject_import(db, admin=admin, import_id=imp.id, reason="  ")
    out = await ext.reject_import(db, admin=admin, import_id=imp.id, reason="license unclear")
    assert out.status == IS.REJECTED and out.review_notes == "license unclear"
    with pytest.raises(DomainError):
        await ext.approve_import(db, admin=admin, import_id=imp.id)
    iid = imp.id
    with pytest.raises(DBAPIError):
        await db.execute(text("UPDATE external_dataset_imports SET status='validated' WHERE id=:i"), {"i": iid})
    await db.rollback()


async def test_only_admin_may_operate_imports(db, make_user, admin, tmp_path) -> None:
    for role in (UserRole.TEACHER, UserRole.STUDENT):
        u = await make_user(role)
        with pytest.raises(DomainError):
            await ext.create_import(db, admin=u, name="n", provider="p", dataset_version="v", language="en", intended_task=T.ASR)
    imp = await new_import(db, admin)
    teacher = await make_user(UserRole.TEACHER)
    with pytest.raises(DomainError):
        await ext.ingest_package(db, admin=teacher, import_id=imp.id, package_path=tmp_path, storage_root=tmp_path)
    with pytest.raises(DomainError):
        await ext.preview(db, admin=teacher, import_id=imp.id)
    with pytest.raises(DomainError):
        await ext.create_import(db, admin=admin, name=" ", provider="p", dataset_version="v", language="en", intended_task=T.ASR)


async def test_original_hash_is_consistent_with_the_common_function(db, admin, tmp_path) -> None:
    imp = await ingest(db, admin, await new_import(db, admin), asr_package(tmp_path, 1), tmp_path)
    await full_approve(db, admin, imp)
    sid = (await db.execute(text("SELECT sample_id FROM external_dataset_records WHERE import_id=:i"), {"i": imp.id})).scalar()
    s = await db.get(TrainingSample, sid)
    assert s.original_sha256 == svc.compute_original_sha256(audio_sha256=s.audio_sha256, transcript=s.original_transcript,
                                                           words=None, ai_evaluation=None, context=s.context)
    f = tmp_path / "store" / "external" / str(imp.id) / s.audio_ref.split(f"external/{imp.id}/")[1]
    assert sha(f) == s.audio_sha256  # the stored audio is exactly what was hashed
