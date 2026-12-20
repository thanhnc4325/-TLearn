"""External Dataset Import service (DS-2) -- an independent, first-class training-data source.

Flow: create_import -> ingest_package (safe extract + validate + duplicate scan, nothing is
approved) -> preview -> review_license (explicit Admin confirmation) -> approve_import | reject_import.
Approval turns the VALID records into `training_samples` (source_type=EXTERNAL) in ONE transaction
(all or nothing). Uploaded data is never treated as approved training data automatically.

Input is a ZIP or a staged directory on the server; the HTTP upload route (size limits, streaming)
needs the separate change request CR-09 and does not exist yet.
"""

import asyncio
import hashlib
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    ExternalFileKind,
    ExternalImportStatus,
    ExternalRecordStatus,
    TrainingReviewDecision,
    TrainingReviewStage,
    TrainingSampleStatus,
    TrainingSourceType,
    TrainingTaskType,
)
from app.models.external_import import ExternalDatasetFile, ExternalDatasetImport, ExternalDatasetRecord
from app.models.training_data import (
    TrainingSample,
    TrainingSampleAnnotation,
    TrainingSampleReview,
    TrainingSampleRevision,
    TrainingSampleScore,
)
from app.models.user import User
from app.services.evaluation import rubric
from app.services.training_data import domain
from app.services.training_data.domain import DomainError, SampleFacts
from app.services.training_data.external import annotations as ann
from app.services.training_data.external import audio_probe
from app.services.training_data.external.zip_safety import (
    ALLOWED_EXTENSIONS,
    UnsafeArchiveError,
    ZipLimits,
    extract_zip,
)
from app.services.training_data.service import compute_original_sha256

S = ExternalImportStatus
ANNOTATION_EXTENSIONS = frozenset({".csv", ".json", ".jsonl", ".txt"})


async def _rollback_keep(db: AsyncSession, *objs: object) -> None:
    """Roll back, then re-load the caller's ORM objects (a rollback expires them, and touching an
    expired attribute from async code would raise MissingGreenlet in the caller)."""
    await db.rollback()
    for o in objs:
        try:
            await db.refresh(o)
        except Exception:  # noqa: BLE001 -- best effort; the original error matters more
            pass


def _need_admin(user: User) -> None:
    if user.role.value != "admin":
        raise DomainError("forbidden", "requires role admin")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def stage_directory(src: Path, dest: Path, limits: ZipLimits) -> list[str]:
    """Copy a server-side directory into managed storage with the same checks as a ZIP."""
    src = Path(src).resolve()
    files = [p for p in src.rglob("*") if not p.is_dir()]
    if len(files) > limits.max_files:
        raise UnsafeArchiveError("too_many_files", f"{len(files)} files > limit {limits.max_files}")
    total = 0
    rels: list[str] = []
    for p in files:
        if p.is_symlink():
            raise UnsafeArchiveError("symlink", f"symlink refused: {p.name}")
        rel = p.relative_to(src).as_posix()
        if p.suffix.lower() not in limits.allowed_extensions:
            raise UnsafeArchiveError("disallowed_extension", f"extension not allowed: {rel}")
        size = p.stat().st_size
        total += size
        if size > limits.max_member_bytes or total > limits.max_total_bytes:
            raise UnsafeArchiveError("too_large", f"size limit exceeded at {rel}")
        rels.append(rel)
    for rel in sorted(rels):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / rel, target)
    return sorted(rels)


async def create_import(
    db: AsyncSession, *, admin: User, name: str, provider: str, dataset_version: str, language: str,
    intended_task: TrainingTaskType, description: str | None = None, source_reference: str | None = None,
) -> ExternalDatasetImport:
    _need_admin(admin)
    if not name.strip() or not provider.strip() or not dataset_version.strip() or not language.strip():
        raise DomainError("metadata_required", "name, provider, dataset_version and language are required")
    imp = ExternalDatasetImport(
        name=name.strip(), provider=provider.strip(), dataset_version=dataset_version.strip(),
        language=language.strip(), intended_task=intended_task, description=description,
        source_reference=source_reference, created_by=admin.id, status=S.UPLOADED, license_reviewed=False,
    )
    db.add(imp)
    await db.commit()
    return imp


async def _existing_audio_hashes(db: AsyncSession, hashes: list[str]) -> set[str]:
    if not hashes:
        return set()
    rows = await db.scalars(select(TrainingSample.audio_sha256).where(TrainingSample.audio_sha256.in_(hashes)))
    return set(rows)


async def ingest_package(
    db: AsyncSession, *, admin: User, import_id: uuid.UUID, package_path: Path, storage_root: Path,
    limits: ZipLimits | None = None,
) -> ExternalDatasetImport:
    """Safe extraction + validation. Never approves. On a structural failure (unsafe archive,
    unparseable annotation file) the import ends `validation_failed` with the reason recorded."""
    _need_admin(admin)
    limits = limits or ZipLimits()
    imp = await db.scalar(select(ExternalDatasetImport).where(ExternalDatasetImport.id == import_id).with_for_update())
    if imp is None:
        raise DomainError("not_found", "import not found")
    if imp.status != S.UPLOADED:
        raise DomainError("bad_state", f"import is '{imp.status.value}', not uploaded")
    imp.status = S.VALIDATING
    await db.flush()

    dest = Path(storage_root) / "external" / str(import_id)
    package_path = Path(package_path)
    try:
        if dest.exists():
            raise UnsafeArchiveError("dest_exists", "destination already exists")
        if package_path.is_dir():
            rels = await asyncio.to_thread(stage_directory, package_path, dest, limits)
        else:
            rels = await asyncio.to_thread(extract_zip, package_path, dest, limits)
        if package_path.is_file():
            package_sha = await asyncio.to_thread(sha256_file, package_path)
        else:
            parts = [f"{r}:{await asyncio.to_thread(sha256_file, dest / r)};" for r in rels]
            package_sha = hashlib.sha256("".join(parts).encode()).hexdigest()
        result = await _validate_and_persist(db, imp, dest, rels)
    except (UnsafeArchiveError, ann.AnnotationError) as exc:
        await _rollback_keep(db, admin)
        if dest.exists() and dest.is_dir():
            shutil.rmtree(dest, ignore_errors=True)
        imp = await db.scalar(select(ExternalDatasetImport).where(ExternalDatasetImport.id == import_id).with_for_update())
        imp.status = S.VALIDATING
        await db.flush()
        imp.status = S.VALIDATION_FAILED
        imp.validation_error = f"{getattr(exc, 'code', 'annotation_error')}: {exc}"
        await db.commit()
        return imp
    imp.package_sha256 = package_sha
    imp.stats = result
    imp.status = S.VALIDATED if result["records"]["valid"] > 0 else S.VALIDATION_FAILED
    if imp.status == S.VALIDATION_FAILED:
        imp.validation_error = "no valid records"
    await db.commit()
    return imp


async def _validate_and_persist(db: AsyncSession, imp: ExternalDatasetImport, dest: Path, rels: list[str]) -> dict:
    audio_rels = [r for r in rels if PurePosixPath(r).suffix.lower() in audio_probe.SUPPORTED_AUDIO_EXTENSIONS]
    ann_rels = [r for r in rels if PurePosixPath(r).suffix.lower() in ANNOTATION_EXTENSIONS]
    unknown = [r for r in rels if r not in audio_rels and r not in ann_rels]
    if unknown:
        raise UnsafeArchiveError("disallowed_extension", f"files with no handler: {unknown[:3]}")

    # ---- files: hash + probe ----
    file_rows: dict[str, ExternalDatasetFile] = {}
    audio_ok: dict[str, str | None] = {}
    audio_sha: dict[str, str] = {}
    for rel in rels:
        path = dest / rel
        ext = PurePosixPath(rel).suffix.lower()
        digest = await asyncio.to_thread(sha256_file, path)
        row = ExternalDatasetFile(import_id=imp.id, relative_path=rel, sha256=digest, size_bytes=path.stat().st_size,
                                  kind=ExternalFileKind.AUDIO if rel in audio_rels else ExternalFileKind.ANNOTATION,
                                  file_format=ext.lstrip("."), valid=True)
        if rel in audio_rels:
            audio_sha[rel] = digest
            try:
                info = await asyncio.to_thread(audio_probe.probe_audio, path)
                row.duration_s, row.sample_rate, row.channels = info.duration_s, info.sample_rate, info.channels
                audio_ok[rel] = None
            except audio_probe.AudioInvalid as exc:
                row.valid, row.error = False, f"{exc.code}: {exc.message}"
                audio_ok[rel] = row.error
        file_rows[rel] = row
        db.add(row)
    await db.flush()

    # ---- records: manifests first, then sidecar transcripts for audio nobody referenced ----
    audio_by_stem = {str(PurePosixPath(r).with_suffix("")): r for r in audio_rels}
    sidecars = {r for r in ann_rels if r.endswith(".txt") and str(PurePosixPath(r).with_suffix("")) in audio_by_stem}
    parsed: list[ann.ParsedRecord] = []
    for rel in sorted(r for r in ann_rels if r not in sidecars):
        parsed.extend(ann.parse_annotation_bytes(rel, (dest / rel).read_bytes(), start_index=len(parsed)))
    referenced = {p.audio for p in parsed if p.audio}
    for rel in sorted(sidecars):
        audio_rel = audio_by_stem[str(PurePosixPath(rel).with_suffix(""))]
        if audio_rel in referenced:
            continue
        text = (dest / rel).read_text(encoding="utf-8-sig").strip()
        parsed.append(ann.ParsedRecord(index=len(parsed), source_file=rel, raw={"audio": audio_rel, "transcript": text},
                                       audio=audio_rel, transcript=text))
    for i, rec in enumerate(parsed):
        rec.index = i

    existing = await _existing_audio_hashes(db, sorted(set(audio_sha.values())))
    seen_first: dict[str, int] = {}
    counts = {"valid": 0, "invalid": 0, "duplicate": 0}
    referenced_audio: set[str] = set()
    for rec in parsed:
        errors = ann.validate_record(rec, task=imp.intended_task, declared_language=imp.language, audio_ok=audio_ok)
        status = ExternalRecordStatus.INVALID if errors else ExternalRecordStatus.VALID
        if rec.audio:
            referenced_audio.add(rec.audio)
        digest = audio_sha.get(rec.audio or "")
        if status == ExternalRecordStatus.VALID and digest:
            if digest in existing:
                status, errors = ExternalRecordStatus.DUPLICATE, ["audio already present in approved training data"]
            elif digest in seen_first:
                status, errors = ExternalRecordStatus.DUPLICATE, [f"duplicate of record #{seen_first[digest]} in this import"]
            else:
                seen_first[digest] = rec.index
        counts[status.value] += 1
        labels = {k: v for k, v in (("scores", rec.scores), ("phoneme_labels", rec.phoneme_labels),
                                    ("dialogue", rec.dialogue), ("evaluation", rec.evaluation),
                                    ("reference_text", rec.reference_text)) if v not in (None, "")}
        frow = file_rows.get(rec.audio or "")
        db.add(ExternalDatasetRecord(
            import_id=imp.id, record_index=rec.index, source_file=rec.source_file, audio_relative_path=rec.audio,
            audio_file_id=frow.id if frow else None, transcript=rec.transcript, language=rec.language,
            speaker_id=rec.speaker_id, labels=labels or None, status=status, errors=errors or None,
        ))
    await db.flush()
    return {
        "files": {"total": len(rels), "audio": len(audio_rels), "annotation": len(ann_rels),
                  "invalid_audio": sum(1 for v in audio_ok.values() if v)},
        "records": {"total": len(parsed), **counts},
        "unreferenced_audio": sorted(set(audio_rels) - referenced_audio),
    }


async def preview(db: AsyncSession, *, admin: User, import_id: uuid.UUID, status: ExternalRecordStatus | None = None,
                  limit: int = 50, offset: int = 0) -> dict:
    _need_admin(admin)
    imp = await db.get(ExternalDatasetImport, import_id)
    if imp is None:
        raise DomainError("not_found", "import not found")
    q = select(ExternalDatasetRecord).where(ExternalDatasetRecord.import_id == import_id)
    if status:
        q = q.where(ExternalDatasetRecord.status == status)
    rows = (await db.scalars(q.order_by(ExternalDatasetRecord.record_index).limit(min(limit, 500)).offset(offset))).all()
    return {
        "import": {"id": str(imp.id), "name": imp.name, "provider": imp.provider, "version": imp.dataset_version,
                   "language": imp.language, "task": imp.intended_task.value, "status": imp.status.value,
                   "license_reviewed": imp.license_reviewed, "license_name": imp.license_name,
                   "usage_rights": imp.usage_rights, "stats": imp.stats, "validation_error": imp.validation_error},
        "records": [{"index": r.record_index, "status": r.status.value, "audio": r.audio_relative_path,
                     "transcript": r.transcript, "speaker_id": r.speaker_id, "errors": r.errors, "labels": r.labels}
                    for r in rows],
    }


async def review_license(db: AsyncSession, *, admin: User, import_id: uuid.UUID, license_name: str, usage_rights: str,
                         legal_basis: str | None, confirmed: bool) -> ExternalDatasetImport:
    """The explicit Admin act of checking license/usage rights. `confirmed=True` must be passed
    deliberately; there is no default and no automatic path."""
    _need_admin(admin)
    if confirmed is not True:
        raise DomainError("confirmation_required", "the Admin must explicitly confirm the license review")
    if not (license_name or "").strip() or not (usage_rights or "").strip():
        raise DomainError("license_required", "license name and usage rights are required")
    imp = await db.scalar(select(ExternalDatasetImport).where(ExternalDatasetImport.id == import_id).with_for_update())
    if imp is None:
        raise DomainError("not_found", "import not found")
    if imp.status != S.VALIDATED:
        raise DomainError("bad_state", "only a validated import can have its license reviewed")
    imp.license_name, imp.usage_rights, imp.legal_basis = license_name.strip(), usage_rights.strip(), legal_basis
    imp.license_reviewed = True
    await db.commit()
    return imp


async def approve_import(db: AsyncSession, *, admin: User, import_id: uuid.UUID) -> ExternalDatasetImport:
    """All-or-nothing: every VALID record becomes an approved EXTERNAL training sample, or none."""
    _need_admin(admin)
    imp = await db.scalar(select(ExternalDatasetImport).where(ExternalDatasetImport.id == import_id).with_for_update())
    if imp is None:
        raise DomainError("not_found", "import not found")
    if imp.status != S.VALIDATED:
        raise DomainError("bad_state", f"import is '{imp.status.value}', not validated")
    if not imp.license_reviewed or not (imp.license_name and imp.usage_rights):
        raise DomainError("license_review_required", "license and usage rights must be reviewed first")
    task = imp.intended_task
    try:
        records = (await db.scalars(select(ExternalDatasetRecord).where(
            ExternalDatasetRecord.import_id == import_id, ExternalDatasetRecord.status == ExternalRecordStatus.VALID
        ).order_by(ExternalDatasetRecord.record_index))).all()
        if not records:
            raise DomainError("no_valid_records", "nothing to approve")
        files = {f.id: f for f in (await db.scalars(select(ExternalDatasetFile).where(ExternalDatasetFile.import_id == import_id))).all()}
        for rec in records:
            f = files[rec.audio_file_id]
            labels = rec.labels or {}
            context = {"reference_text": labels.get("reference_text"), "dialogue": labels.get("dialogue"),
                       "provenance": {"source": "external_dataset", "import_id": str(imp.id), "dataset": imp.name,
                                      "dataset_version": imp.dataset_version, "provider": imp.provider,
                                      "license": imp.license_name, "record_index": rec.record_index,
                                      "audio_sha256": f.sha256}}
            context = {k: v for k, v in context.items() if v not in (None, "")}
            sample = TrainingSample(
                source_type=TrainingSourceType.EXTERNAL, task_type=task, source_record_id=rec.id, owner_user_id=None,
                source_group=f"external:{imp.id}:{rec.speaker_id or 'unknown'}", language=imp.language,
                audio_ref=f"external/{imp.id}/{f.relative_path}", audio_sha256=f.sha256,
                original_transcript=rec.transcript, original_transcript_words=None, ai_evaluation=None,
                ai_model_snapshot=None, context=context or None,
                original_sha256=compute_original_sha256(audio_sha256=f.sha256, transcript=rec.transcript, words=None,
                                                        ai_evaluation=None, context=context or None),
                status=domain.INITIAL_STATUS[TrainingSourceType.EXTERNAL],
            )
            db.add(sample)
            await db.flush()
            kinds: set[str] = set()
            complete_scores = False
            if labels.get("scores"):
                # dataset-provided labels are human reference labels made without the AI result
                rubric.validate_scores(labels["scores"])
                rev = TrainingSampleRevision(sample_id=sample.id, revision_no=1, author_user_id=admin.id,
                                             comment=f"reference scores from external dataset {imp.name} {imp.dataset_version}",
                                             independent=True)
                db.add(rev)
                await db.flush()
                for dim, val in labels["scores"].items():
                    db.add(TrainingSampleScore(revision_id=rev.id, dimension=dim, score=val))
                complete_scores = set(labels["scores"]) == set(rubric.DIMENSIONS)
            if labels.get("phoneme_labels"):
                db.add(TrainingSampleAnnotation(sample_id=sample.id, author_user_id=admin.id, kind="pronunciation_label",
                                                payload={"labels": labels["phoneme_labels"]}))
                kinds.add("pronunciation_label")
            if labels.get("evaluation"):
                db.add(TrainingSampleAnnotation(sample_id=sample.id, author_user_id=admin.id, kind="dialogue_evaluation_label",
                                                payload={"evaluation": labels["evaluation"]}))
                kinds.add("dialogue_evaluation_label")
            domain.check_sample_transition(
                SampleFacts(source_type=TrainingSourceType.EXTERNAL, task_type=task, status=TrainingSampleStatus.PENDING_ADMIN,
                            has_complete_independent_scores=complete_scores, context=context or None,
                            annotation_kinds=frozenset(kinds), external_transcript_verified=rec.transcript is not None),
                TrainingSampleStatus.APPROVED, actor="admin")
            db.add(TrainingSampleReview(sample_id=sample.id, stage=TrainingReviewStage.ADMIN,
                                        decision=TrainingReviewDecision.APPROVED, reviewer_user_id=admin.id,
                                        reason=f"approved with external import {imp.name} {imp.dataset_version}"))
            await db.flush()
            sample.status = TrainingSampleStatus.APPROVED
            rec.sample_id = sample.id
            await db.flush()
        imp.status = S.APPROVED
        imp.reviewed_by = admin.id
        imp.reviewed_at = datetime.now(UTC)
        await db.commit()
    except Exception:
        await _rollback_keep(db, admin, imp)
        raise
    return imp


async def reject_import(db: AsyncSession, *, admin: User, import_id: uuid.UUID, reason: str) -> ExternalDatasetImport:
    _need_admin(admin)
    if not (reason or "").strip():
        raise DomainError("reason_required", "a reason is required")
    imp = await db.scalar(select(ExternalDatasetImport).where(ExternalDatasetImport.id == import_id).with_for_update())
    if imp is None:
        raise DomainError("not_found", "import not found")
    if imp.status not in (S.UPLOADED, S.VALIDATED, S.VALIDATION_FAILED):
        raise DomainError("bad_state", f"cannot reject an import that is '{imp.status.value}'")
    imp.status = S.REJECTED
    imp.reviewed_by = admin.id
    imp.reviewed_at = datetime.now(UTC)
    imp.review_notes = reason.strip()
    await db.commit()
    return imp
