"""Training-data Admin API (FEATURE-FLAGGED, default OFF -- see router.py).

Admin-only (enforced here, in the backend): External Dataset Import, sample inbox/decisions, Teacher
Training Tasks, approved pool, dataset versioning, benchmark exclusions. Nothing here trains a model,
creates a dataset version automatically, or approves anything without an explicit Admin request.
"""

import shutil
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.training_http import audio_response, call
from app.core.config import get_settings
from app.core.deps import require_role
from app.db.session import get_db
from app.models.enums import (
    ExternalImportStatus,
    ExternalRecordStatus,
    TeacherTaskStatus,
    TrainingSampleStatus,
    TrainingSourceType,
    TrainingTaskType,
    UserRole,
)
from app.models.training_data import TrainingBenchmarkExclusion, TrainingSample
from app.models.user import User
from app.schemas.training_data import (
    AdultAttestationRequest,
    GoldConfigDecision,
    GoldConfigProposal,
    IngestRequest,
    AssignRequest,
    DatasetCreate,
    ErasureRequest,
    ExclusionRequest,
    ExternalImportCreate,
    LicenseReviewRequest,
    LockRequest,
    MembersRequest,
    PolicyApproveRequest,
    PolicyDraftRequest,
    PolicyEditRequest,
    PolicyFromProposalRequest,
    PolicyRevokeRequest,
    RejectRequest,
    SampleDecisionRequest,
    TeacherTaskCreate,
    WithdrawRequest,
)
from app.services.training_data import claims, policy_service as pol, queries, retention_service as retention
from app.services.training_data import ingestion_service as ingestion
from app.services.training_data import external_import_service as ext
from app.services.training_data import service as svc
from app.services.training_data import consent_overview
from app.services.training_data import labeling_eligibility as eligibility
from app.services.training_data import teacher_task_service as tts
from app.services.training_data.audio_store import resolve_audio_path, training_root, write_limited
from app.services.training_data.domain import DomainError

router = APIRouter(prefix="/admin/training-data", tags=["training-data-admin"])


def _admin():  # noqa: ANN202
    return Depends(require_role(UserRole.ADMIN))


def _404(what: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"Không tìm thấy {what}.")


@router.get("/overview")
async def overview(_: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await queries.overview(db)


# ---- A. Student / all-source sample inbox ----------------------------------------------------------


@router.get("/samples")
async def list_samples(source: TrainingSourceType | None = None, sample_status: TrainingSampleStatus | None = Query(None, alias="status"),
                       task: TrainingTaskType | None = None, language: str | None = Query(None, max_length=16),
                       page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                       _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await queries.list_samples(db, source=source, status=sample_status, task=task, language=language,
                                      page=page, page_size=page_size)


@router.get("/samples/{sample_id}")
async def get_sample(sample_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    s = await db.get(TrainingSample, sample_id)
    if s is None:
        raise _404("mẫu")
    return await queries.sample_view(db, s, admin)


@router.get("/samples/{sample_id}/audio")
async def sample_audio(sample_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)):  # noqa: ANN201
    s = await db.get(TrainingSample, sample_id)
    if s is None or not await claims.can_access_sample(db, admin, s, audio=True):
        raise _404("âm thanh")
    try:
        return audio_response(resolve_audio_path(s.audio_ref))
    except DomainError as exc:
        raise _404("âm thanh") from exc


@router.post("/samples/{sample_id}/decision")
async def decide_sample(sample_id: uuid.UUID, payload: SampleDecisionRequest, admin: User = _admin(),
                        db: AsyncSession = Depends(get_db)) -> dict:
    if payload.decision == "approved" and not (payload.reason or "").strip():
        # final integration round: an Admin approval always records WHY (identity, time, decision, reason and the policy/consent references are all kept)
        raise HTTPException(status_code=422, detail="Cần ghi lý do khi duyệt mẫu.")
    s = await call(db, svc.admin_decide(db, sample_id=sample_id, admin=admin, decision=payload.as_enum(), reason=payload.reason))
    return {"id": str(s.id), "status": s.status.value}


@router.get("/samples/{sample_id}/ingestion-eligibility")
async def ingestion_eligibility(sample_id: uuid.UUID, version_id: uuid.UUID | None = None, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """The list of re-verified conditions for putting this approved sample into a draft dataset version (read-only)."""
    return await call(db, ingestion.evaluate(db, sample_id=sample_id, version_id=version_id))


@router.post("/samples/{sample_id}/ingest")
async def ingest_sample(sample_id: uuid.UUID, payload: IngestRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Admin approval is NOT ingestion: this re-verifies consent, participation, adult status, capture time, retention, duplicates and the version state, then adds the member (or refuses, with an audit event)."""
    return await call(db, ingestion.ingest(db, admin=admin, sample_id=sample_id, version_id=payload.version_id))


@router.post("/samples/{sample_id}/release-claim")
async def release_claim(sample_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    await call(db, claims.release_claim(db, user=admin, sample_id=sample_id))
    return {"ok": True}


@router.get("/dataset-versions-needing-replacement")
async def versions_needing_replacement(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Locked dataset versions that still contain a sample whose consent was withdrawn (immutable, but
    must be superseded by a new version before the next training run)."""
    ids = await call(db, svc.versions_needing_replacement(db))
    return {"version_ids": [str(i) for i in ids]}


@router.get("/dataset-versions/{version_id}/training-eligibility")
async def version_training_eligibility(version_id: uuid.UUID, _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Master 4.2 (G3): may a training run use this locked version? Lists every member that is withdrawn, audio-deleted or without an effective consent."""
    blockers = await call(db, svc.version_blockers(db, version_id))
    try:
        await svc.assert_version_trainable(db, version_id)
        ok = True
    except DomainError:
        ok = False
    return {"version_id": str(version_id), "trainable": ok and not blockers, "blockers": blockers}


@router.post("/dataset-versions/{version_id}/replacement", status_code=status.HTTP_201_CREATED)
async def replace_version(version_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Locked versions are never edited: this creates a NEW draft containing only the still-usable members and records old -> new append-only."""
    return await call(db, svc.create_replacement(db, admin=admin, version_id=version_id))


# ---- Master 4.2: consent policy governance (D12), adult attestation (D6), retention / erasure (D1, D2) -----------------------


@router.get("/consent-policies")
async def list_consent_policies(audience: str | None = None, _: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, pol.list_policies(db, audience))


@router.get("/consent-policies/{audience}/{version}")
async def get_consent_policy(audience: str, version: str, _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    p = await call(db, pol.get_policy(db, audience, version))
    if p is None:
        raise _404("chính sách")
    return {**pol.policy_view(p), "events": await call(db, pol.policy_events(db, audience, version))}


@router.post("/consent-policies", status_code=status.HTTP_201_CREATED)
async def create_consent_policy(payload: PolicyDraftRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return pol.policy_view(await call(db, pol.create_draft(db, admin=admin, audience=payload.audience, version=payload.version, title=payload.title, body=payload.text)))


@router.post("/consent-policies/from-proposal", status_code=status.HTTP_201_CREATED)
async def create_consent_policy_from_proposal(payload: PolicyFromProposalRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Loads the packaged PROPOSAL text as a DRAFT. It is not approved and (while it holds a required placeholder) cannot be."""
    return pol.policy_view(await call(db, pol.create_draft_from_proposal(db, admin=admin, audience=payload.audience, version=payload.version)))


@router.put("/consent-policies/{audience}/{version}")
async def edit_consent_policy_draft(audience: str, version: str, payload: PolicyEditRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return pol.policy_view(await call(db, pol.update_draft(db, admin=admin, audience=audience, version=version, title=payload.title, body=payload.text)))


@router.post("/consent-policies/{audience}/{version}/approve")
async def approve_consent_policy(audience: str, version: str, payload: PolicyApproveRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """The approving Admin types the exact version, the exact SHA-256, a reason and the legal review reference; identity and time are recorded and the database writes the audit event."""
    return pol.policy_view(await call(db, pol.approve(db, admin=admin, audience=audience, version=version, confirm_version=payload.confirm_version,
                                                      confirm_sha256=payload.confirm_sha256, reason=payload.reason, legal_review_reference=payload.legal_review_reference)))


@router.post("/consent-policies/{audience}/{version}/revoke")
async def revoke_consent_policy(audience: str, version: str, payload: PolicyRevokeRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return pol.policy_view(await call(db, pol.revoke(db, admin=admin, audience=audience, version=version, reason=payload.reason)))


@router.get("/adult-attestations")
async def list_adult_attestations(_: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, pol.list_attestations(db))


@router.post("/adult-attestations", status_code=status.HTTP_201_CREATED)
async def attest_adult(payload: AdultAttestationRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    a = await call(db, pol.attest_adult(db, admin=admin, user_id=payload.user_id, status=payload.status, basis=payload.basis, note=payload.note,
                                         method=payload.method, evidence_ref=payload.evidence_ref))
    return {"user_id": str(a.user_id), "status": a.status, "basis": a.basis, "at": a.created_at}


@router.post("/retention/run")
async def run_retention(dry_run: bool = True, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """24-month retention (D1). Defaults to a DRY RUN; the scheduled worker job calls the same function with dry_run=False."""
    return await call(db, retention.run_expiry(db, dry_run=dry_run))


@router.post("/samples/{sample_id}/erase")
async def erase_sample_audio(sample_id: uuid.UUID, payload: ErasureRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """D2: executes a verified erasure request for one sample's audio (reason = the request reference). The sample row and the audit history stay."""
    return await call(db, retention.erase_sample(db, admin=admin, sample_id=sample_id, reason=payload.reason))


@router.get("/samples/{sample_id}/audio-deletions")
async def sample_audio_deletions(sample_id: uuid.UUID, _: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, retention.deletion_history(db, sample_id))


@router.get("/claims")
async def list_claims(limit: int = Query(100, ge=1, le=500), admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, claims.admin_claims(db, limit=limit))


@router.get("/samples/{sample_id}/claim-events")
async def sample_claim_events(sample_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, claims.claim_events(db, sample_id=sample_id))


# ---- C. External dataset import ---------------------------------------------------------------------


@router.post("/external-imports", status_code=status.HTTP_201_CREATED)
async def create_import(payload: ExternalImportCreate, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    imp = await call(db, ext.create_import(
        db, admin=admin, name=payload.name, provider=payload.provider, dataset_version=payload.dataset_version,
        language=payload.language, intended_task=payload.intended_task, description=payload.description,
        source_reference=payload.source_reference))
    return queries.import_row(imp)


@router.get("/external-imports")
async def list_imports(import_status: ExternalImportStatus | None = Query(None, alias="status"),
                       page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                       _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await queries.list_imports(db, status=import_status, page=page, page_size=page_size)


@router.get("/external-imports/{import_id}")
async def get_import(import_id: uuid.UUID, _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    d = await queries.import_detail(db, import_id)
    if d is None:
        raise _404("bộ dữ liệu import")
    return d


@router.get("/external-imports/{import_id}/records")
async def import_records(import_id: uuid.UUID, record_status: ExternalRecordStatus | None = Query(None, alias="status"),
                         page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                         admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, ext.preview(db, admin=admin, import_id=import_id, status=record_status,
                                      limit=page_size, offset=(page - 1) * page_size))


@router.post("/external-imports/{import_id}/package")
async def upload_package(import_id: uuid.UUID, file: UploadFile = File(...), admin: User = _admin(),
                         db: AsyncSession = Depends(get_db)) -> dict:
    """Upload a dataset ZIP and validate it (never approves). Limited to `max_upload_size_mb` -- the
    same ceiling the request-size middleware already enforces; larger datasets need CR-09."""
    settings = get_settings()
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=415, detail="Chỉ nhận gói dữ liệu dạng .zip.")
    imp = await db.get(ext.ExternalDatasetImport, import_id)
    if imp is None:
        raise _404("bộ dữ liệu import")
    if imp.status != ExternalImportStatus.UPLOADED:
        raise HTTPException(status_code=409, detail=f"Import đang ở trạng thái '{imp.status.value}', không nhận gói mới.")
    tmp = Path(tempfile.mkdtemp(prefix="thl-import-"))
    try:
        zip_path = tmp / "package.zip"
        await call(db, write_limited(file.read, zip_path, settings.max_upload_size_mb * 1024 * 1024))
        result = await call(db, ext.ingest_package(db, admin=admin, import_id=import_id, package_path=zip_path,
                                                   storage_root=training_root()))
        return queries.import_row(result)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@router.post("/external-imports/{import_id}/license-review")
async def license_review(import_id: uuid.UUID, payload: LicenseReviewRequest, admin: User = _admin(),
                         db: AsyncSession = Depends(get_db)) -> dict:
    imp = await call(db, ext.review_license(db, admin=admin, import_id=import_id, license_name=payload.license_name,
                                            usage_rights=payload.usage_rights, legal_basis=payload.legal_basis,
                                            confirmed=payload.confirmed))
    return queries.import_row(imp)


@router.post("/external-imports/{import_id}/approve")
async def approve_import(import_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    imp = await call(db, ext.approve_import(db, admin=admin, import_id=import_id))
    return queries.import_row(imp)


@router.post("/external-imports/{import_id}/reject")
async def reject_import(import_id: uuid.UUID, payload: RejectRequest, admin: User = _admin(),
                        db: AsyncSession = Depends(get_db)) -> dict:
    imp = await call(db, ext.reject_import(db, admin=admin, import_id=import_id, reason=payload.reason))
    return queries.import_row(imp)


# ---- B. Teacher training tasks ------------------------------------------------------------------------


@router.get("/teachers")
async def list_teachers(_: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    rows = (await db.scalars(select(User).where(User.role == UserRole.TEACHER, User.is_active.is_(True)).order_by(User.full_name))).all()
    return [{"id": str(u.id), "full_name": u.full_name, "email": u.email} for u in rows]


@router.post("/teacher-tasks", status_code=status.HTTP_201_CREATED)
async def create_task(payload: TeacherTaskCreate, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    t = await call(db, tts.create_task(db, admin=admin, **payload.model_dump()))
    return queries.task_row(t)


@router.get("/teacher-tasks")
async def list_tasks(task_status: TeacherTaskStatus | None = Query(None, alias="status"), page: int = Query(1, ge=1),
                     page_size: int = Query(20, ge=1, le=100), _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await queries.list_tasks(db, status=task_status, page=page, page_size=page_size)


@router.get("/teacher-tasks/{task_id}")
async def get_task(task_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    t = await db.get(tts.TeacherTrainingTask, task_id)
    if t is None:
        raise _404("nhiệm vụ")
    return {**queries.task_row(t), "progress": await call(db, tts.task_progress(db, admin=admin, task_id=task_id))}


@router.post("/teacher-tasks/{task_id}/assign")
async def assign(task_id: uuid.UUID, payload: AssignRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    teachers = (await db.scalars(select(User).where(User.id.in_(payload.teacher_ids)))).all()
    if len(teachers) != len(set(payload.teacher_ids)):
        raise HTTPException(status_code=422, detail="Có giáo viên không tồn tại.")
    rows = await call(db, tts.assign_teachers(db, admin=admin, task_id=task_id, teachers=list(teachers), group_label=payload.group_label))
    return {"assigned": len(rows)}


@router.post("/teacher-tasks/{task_id}/withdraw")
async def withdraw(task_id: uuid.UUID, payload: WithdrawRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    await call(db, tts.withdraw_assignment(db, admin=admin, task_id=task_id, teacher_id=payload.teacher_id))
    return {"ok": True}


@router.post("/teacher-tasks/{task_id}/{action}")
async def task_action(task_id: uuid.UUID, action: str, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    fn = {"publish": tts.publish_task, "close": tts.close_task, "cancel": tts.cancel_task}.get(action)
    if fn is None:
        raise _404("thao tác")
    t = await call(db, fn(db, admin=admin, task_id=task_id))
    return queries.task_row(t)


@router.get("/teacher-tasks/{task_id}/progress")
async def task_progress(task_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, tts.task_progress(db, admin=admin, task_id=task_id))


# ---- D. Approved pool, datasets, exclusions -------------------------------------------------------------


@router.get("/approved")
async def approved_pool(source: TrainingSourceType | None = None, task: TrainingTaskType | None = None,
                        language: str | None = Query(None, max_length=16), page: int = Query(1, ge=1),
                        page_size: int = Query(20, ge=1, le=100), _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await queries.list_samples(db, source=source, status=TrainingSampleStatus.APPROVED, task=task,
                                      language=language, page=page, page_size=page_size)


@router.get("/datasets")
async def list_datasets(_: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await queries.list_datasets(db)


@router.post("/datasets", status_code=status.HTTP_201_CREATED)
async def create_dataset(payload: DatasetCreate, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    d = await call(db, svc.create_dataset(db, admin=admin, name=payload.name, task_type=payload.task_type, description=payload.description))
    return {"id": str(d.id), "name": d.name, "task": d.task_type.value}


@router.post("/datasets/{dataset_id}/versions", status_code=status.HTTP_201_CREATED)
async def create_version(dataset_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    v = await call(db, svc.create_version(db, admin=admin, dataset_id=dataset_id))
    return {"id": str(v.id), "version_no": v.version_no, "status": v.status.value}


@router.get("/dataset-versions/{version_id}")
async def get_version(version_id: uuid.UUID, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
                      _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    d = await queries.version_detail(db, version_id, page=page, page_size=page_size)
    if d is None:
        raise _404("phiên bản dataset")
    d["blockers"] = await call(db, svc.version_blockers(db, version_id))   # Master 4.2: members that may no longer be used
    return d


@router.post("/dataset-versions/{version_id}/members")
async def add_members(version_id: uuid.UUID, payload: MembersRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Adds each sample independently; per-sample refusals (not approved, task mismatch, leakage, consent…)
    are reported, never silently skipped."""
    added, refused = 0, []
    for sid in dict.fromkeys(payload.sample_ids):
        try:
            await svc.add_member(db, admin=admin, version_id=version_id, sample_id=sid)
            added += 1
        except DomainError as exc:
            if exc.code == "version_not_draft":
                raise HTTPException(status_code=409, detail=exc.message) from exc
            refused.append({"sample_id": str(sid), "code": exc.code, "message": exc.message})
        except Exception:  # noqa: BLE001 -- DB guard / duplicate member
            await db.rollback()
            refused.append({"sample_id": str(sid), "code": "refused", "message": "Mẫu bị từ chối bởi quy tắc toàn vẹn dữ liệu (trùng hoặc không hợp lệ)."})
    return {"added": added, "refused": refused}


@router.post("/dataset-versions/{version_id}/lock")
async def lock_version(version_id: uuid.UUID, payload: LockRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    ratios = {"train": payload.train, "validation": payload.validation, "test": payload.test}
    v = await call(db, svc.lock_version(db, admin=admin, version_id=version_id, seed=payload.seed,
                                        ratios={k: x for k, x in ratios.items() if x > 0}))
    return {"id": str(v.id), "status": v.status.value, "member_count": v.member_count, "content_sha256": v.content_sha256}


@router.get("/exclusions")
async def list_exclusions(_: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await queries.list_exclusions(db)


@router.post("/exclusions", status_code=status.HTTP_201_CREATED)
async def add_exclusion(payload: ExclusionRequest, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    async def _add():  # noqa: ANN202
        e = TrainingBenchmarkExclusion(kind=payload.kind, value=payload.value, reason=payload.reason, created_by=admin.id)
        db.add(e)
        await db.commit()
        return e

    e = await call(db, _add())
    return {"id": str(e.id), "kind": e.kind, "value": e.value}


# ---- Round 14 (owner decision B): agreement criteria for the two-Teacher gold review. Proposing is free; APPROVING needs the owner's authorization reference. ----
@router.get("/gold-review/configs")
async def gold_configs(_: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    from app.services.training_data import gold_review

    cur = await gold_review.current_config(db)
    return {"current": None if cur is None else {"version": cur["version"], "criteria": cur["criteria"]}, "configs": await gold_review.list_configs(db),
            "note": "No criteria are approved by the system. Until an Admin approves a version with the owner's authorization reference, reviewed pairs wait as criteria_not_approved."}


@router.post("/gold-review/configs", status_code=status.HTTP_201_CREATED)
async def propose_gold_config(payload: GoldConfigProposal, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    from app.services.training_data import gold_review

    return await call(db, gold_review.propose_config(db, admin=admin, version=payload.version, criteria=payload.criteria, note=payload.note))


@router.post("/gold-review/configs/{version}/decision")
async def decide_gold_config(version: str, payload: GoldConfigDecision, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    from app.services.training_data import gold_review

    return await call(db, gold_review.decide_config(db, admin=admin, version=version, decision=payload.decision, reason=payload.reason,
                                                    authorization_ref=payload.authorization_ref))


# ---- Consent & labeling workflow (2026-12-14): centralized consent status and Owner/Admin diagnostics (READ-ONLY, Admin only) -----------------------


@router.get("/consent-status/summary")
async def consent_status_summary(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Counts per state (NOT_DECIDED / GRANTED / DECLINED / WITHDRAWN / RECONSENT_REQUIRED) for Students and Teachers, side by side, never merged."""
    return await call(db, consent_overview.summary(db, admin=admin))


@router.get("/consent-status/users/{user_id}")
async def consent_status_user(user_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """One account: the state of the decision that applies to its role, the append-only history and the audit events."""
    return await call(db, consent_overview.user_detail(db, admin=admin, user_id=user_id))


@router.get("/diagnostics/labeling-pipeline")
async def labeling_pipeline_diagnostics(limit: int = Query(200, ge=1, le=1000), admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Why recent COMPLETED Student submissions are / are not labeling candidates: reason-code counts, flags, programme and queue state. No content."""
    return await call(db, eligibility.pipeline_diagnostics(db, admin=admin, limit=limit))


@router.get("/diagnostics/submissions/{submission_id}/eligibility")
async def submission_labeling_eligibility(submission_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Every failing condition of ONE submission, with stable reason codes. Never creates a sample or a consent."""
    return await call(db, eligibility.submission_eligibility(db, admin=admin, submission_id=submission_id))
