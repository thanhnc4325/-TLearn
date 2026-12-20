"""Admin AI Center API (Master 3) -- FEATURE-FLAGGED, default OFF (settings.ai_center_api_enabled / env AI_CENTER_API_ENABLED).

Mounted by router.py only when the flag is on; with the flag off these routes do not exist (404). Every route is Admin-only (enforced here, in the backend), validated,
and every write is audited and idempotent (Idempotency-Key header required). No route deletes anything, edits identity columns, activates a model or changes what
serves a request. Requires the registry migrations plus n5j0f2h4c6e8 (audit + evaluation request tables).
"""
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.ai_center import (
    ApproveModelRequest,
    CancelRequest,
    CreateDatasetRequest,
    CreateDatasetVersionRequest,
    CreateEvaluationRequest,
    CreateTrainingJobRequest,
    RejectModelRequest,
    ResumeTrainingJobRequest,
    UpdateDeclarationRequest,
)
from app.services.ai import center_service as svc
from app.services.ai import ops_service as ops

router = APIRouter(prefix="/admin/ai/center", tags=["admin-ai-center"])

Admin = Annotated[User, Depends(require_role(UserRole.ADMIN))]
Db = Annotated[AsyncSession, Depends(get_db)]
IdemKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=80, pattern=r"^[A-Za-z0-9._:-]+$")]


async def _run(coro, db: AsyncSession, actor: User, action: str, entity_type: str, entity_id: str | None):  # noqa: ANN001, ANN202
    try:
        return await coro
    except svc.CenterError as exc:
        if exc.status != 404:
            await svc.record_rejection(db, actor, action, entity_type, entity_id, exc.code)
        raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message, "detail": exc.detail}) from exc


async def _read(coro):  # noqa: ANN001, ANN202
    try:
        return await coro
    except svc.CenterError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message, "detail": exc.detail}) from exc


# ---- operations (Round 10, read-only): speaking run history + retry audit, reliability, system health, governance gate state
@router.get("/speaking-runs")
async def speaking_runs(_: Admin, db: Db, limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0),
                        status: str | None = Query(None, pattern="^(in_progress|completed|failed)$"), retried: bool | None = None) -> dict:
    return await ops.speaking_runs(db, status=status, retried=retried, limit=limit, offset=offset)


@router.get("/speaking-reliability")
async def speaking_reliability(_: Admin, db: Db, days: int = Query(7, ge=1, le=90)) -> dict:
    return await ops.speaking_reliability(db, days=days)


@router.get("/health")
async def ai_health(_: Admin, db: Db) -> dict:
    return await ops.health(db)


@router.get("/governance")
async def governance(_: Admin, db: Db) -> dict:
    return await ops.governance(db)


# ---- dashboard / audit / serving (read-only)
@router.get("/dashboard")
async def dashboard(_: Admin, db: Db) -> dict:
    return await svc.dashboard(db)


@router.get("/audit")
async def audit(_: Admin, db: Db, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                entity_type: str | None = Query(None, pattern="^(dataset_version|training_job|evaluation_request|evaluation_run|model_version|registry)$")) -> dict:
    return await svc.audit_history(db, limit=limit, offset=offset, entity_type=entity_type)


@router.get("/audit/runner")
async def runner_audit(_: Admin, db: Db, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), queue: str | None = Query(None, pattern="^(evaluation|resume)$"),
                       request_id: uuid.UUID | None = None) -> dict:
    return await svc.runner_audit(db, queue=queue, request_id=request_id, limit=limit, offset=offset)


@router.get("/serving")
async def serving(_: Admin, db: Db) -> dict:
    return await svc.serving(db)


# ---- datasets (metadata workflow only: never deleted or overwritten; locked versions are immutable; a change is a new draft version)
@router.get("/datasets")
async def datasets(_: Admin, db: Db) -> list[dict]:
    return await svc.list_datasets(db)


@router.get("/datasets/versions/{version_id}")
async def dataset_version(version_id: uuid.UUID, _: Admin, db: Db, split: str | None = Query(None, pattern="^(train|val|test)$")) -> dict:
    return await _read(svc.dataset_eligibility(db, version_id, for_split=split))


@router.post("/datasets", status_code=201)
async def create_dataset(body: CreateDatasetRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.create_dataset(db, admin, body, key), db, admin, "dataset.create", "dataset_version", None)


@router.post("/datasets/{dataset_id}/versions", status_code=201)
async def create_dataset_version(dataset_id: uuid.UUID, body: CreateDatasetVersionRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.create_dataset_version(db, admin, dataset_id, body, key), db, admin, "dataset.version", "dataset_version", None)


@router.post("/datasets/versions/{version_id}/declaration")
async def update_declaration(version_id: uuid.UUID, body: UpdateDeclarationRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.update_declaration(db, admin, version_id, body, key), db, admin, "dataset.declaration", "dataset_version", str(version_id))


# ---- training jobs
@router.get("/training/jobs")
async def jobs(_: Admin, db: Db, status: str | None = Query(None, pattern="^(queued|running|completed|failed|cancelled)$"),
               limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict:
    return await svc.list_jobs(db, status=status, limit=limit, offset=offset)


@router.get("/training/jobs/{job_id}")
async def job(job_id: uuid.UUID, _: Admin, db: Db) -> dict:
    return await _read(svc.job_detail(db, job_id))


@router.get("/training/jobs/{job_id}/events")
async def job_events(job_id: uuid.UUID, _: Admin, db: Db, after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                     kind: list[str] | None = Query(None)) -> dict:
    if kind and any(k not in ("log", "metric", "gpu") for k in kind):
        raise HTTPException(status_code=422, detail={"code": "kind_invalid", "message": "kind must be log, metric or gpu"})
    return await _read(svc.job_events(db, job_id, after=after, limit=limit, kinds=kind))


@router.post("/training/jobs", status_code=201)
async def create_job(body: CreateTrainingJobRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.create_job(db, admin, body, key), db, admin, "training_job.create", "training_job", None)


@router.post("/training/jobs/{job_id}/resume", status_code=202)
async def resume_job(job_id: uuid.UUID, body: ResumeTrainingJobRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.resume_job(db, admin, job_id, body, key), db, admin, "training_job.resume", "training_job", str(job_id))


@router.post("/training/resume-requests/{request_id}/cancel")
async def cancel_resume(request_id: uuid.UUID, body: CancelRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.cancel_resume_request(db, admin, request_id, body, key), db, admin, "resume.cancel", "training_job", str(request_id))


@router.post("/training/jobs/{job_id}/cancel")
async def cancel_job(job_id: uuid.UUID, body: CancelRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.cancel_job(db, admin, job_id, body, key), db, admin, "training_job.cancel", "training_job", str(job_id))


# ---- evaluation (immutable once finished; a re-evaluation is a new request/run)
@router.get("/evaluations")
async def evaluations(_: Admin, db: Db, limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict:
    return await svc.list_evaluations(db, limit=limit, offset=offset)


@router.get("/evaluations/compare")
async def compare(_: Admin, db: Db, candidate_run_id: uuid.UUID, baseline_run_id: uuid.UUID) -> dict:
    return await _read(svc.compare_runs(db, candidate_run_id, baseline_run_id))


@router.get("/evaluations/{run_id}")
async def evaluation(run_id: uuid.UUID, _: Admin, db: Db) -> dict:
    return await _read(svc.evaluation_detail(db, run_id))


@router.post("/evaluations/requests", status_code=201)
async def request_evaluation(body: CreateEvaluationRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.create_evaluation_request(db, admin, body, key), db, admin, "evaluation.request", "evaluation_request", None)


@router.post("/evaluations/requests/{request_id}/cancel")
async def cancel_evaluation(request_id: uuid.UUID, body: CancelRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.cancel_evaluation_request(db, admin, request_id, body, key), db, admin, "evaluation.cancel", "evaluation_request", str(request_id))


# ---- model registry view + approval (no activation route exists)
@router.get("/models")
async def models(_: Admin, db: Db) -> list[dict]:
    return await svc.list_models(db)


@router.get("/models/{version_id}/approval-package")
async def approval_package(version_id: uuid.UUID, _: Admin, db: Db) -> dict:
    return await _read(svc.approval_package(db, version_id))


@router.get("/models/{version_id}/lineage")
async def lineage(version_id: uuid.UUID, _: Admin, db: Db) -> dict:
    return await _read(svc.model_lineage(db, version_id))


@router.post("/models/{version_id}/approve")
async def approve(version_id: uuid.UUID, body: ApproveModelRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.approve_model(db, admin, version_id, body, key), db, admin, "model.approve", "model_version", str(version_id))


@router.post("/models/{version_id}/reject")
async def reject(version_id: uuid.UUID, body: RejectModelRequest, admin: Admin, db: Db, key: IdemKey) -> dict:
    return await _run(svc.reject_model(db, admin, version_id, body, key), db, admin, "model.reject", "model_version", str(version_id))
