"""Model Registry admin API -- FEATURE-FLAGGED, default OFF.

Mounted by `router.py` only when `settings.model_registry_api_enabled` is true (env
MODEL_REGISTRY_API_ENABLED); with the flag off these routes do not exist (404). All routes are
Admin-only (enforced here, in the backend) and need the registry migration chain applied -- until
then the flag must stay off. No route changes which model serves a request: the resolver is SMS-B.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import require_role
from app.db.session import get_db
from app.models.enums import AiTask, UserRole
from app.models.user import User
from app.schemas.model_registry import (
    AudienceRequest,
    CreateBindingRequest,
    DeactivateBindingRequest,
    FallbackRequest,
    RecommendedRequest,
    RegisterVersionRequest,
    ResolutionModeRequest,
    TransitionRequest,
)
from app.services.ai.model_registry import admin_service as admin_svc
from app.services.ai.model_registry import service as reg
from app.services.ai.model_registry.lifecycle import TransitionError

router = APIRouter(prefix="/admin/ai/registry", tags=["admin-ai-registry"])

_STATUS = {"not_found": 404, "admin_required": 403, "forbidden": 403}


def _raise(exc: TransitionError) -> HTTPException:
    return HTTPException(status_code=_STATUS.get(exc.code, 409), detail={"code": exc.code, "message": exc.message})


async def _guard(coro):  # noqa: ANN001, ANN202
    try:
        return await coro
    except TransitionError as exc:
        raise _raise(exc) from exc


def _admin():  # noqa: ANN202
    return Depends(require_role(UserRole.ADMIN))


@router.get("/models")
async def list_models(_: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await admin_svc.list_models(db)


@router.get("/versions/{version_id}")
async def get_version(version_id: uuid.UUID, _: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await _guard(admin_svc.version_detail(db, version_id))


@router.post("/versions", status_code=status.HTTP_201_CREATED)
async def register_version(payload: RegisterVersionRequest, admin: User = _admin(),
                           db: AsyncSession = Depends(get_db)) -> dict:
    v = await _guard(reg.register_version(
        db, actor=admin, model_key=payload.model_key, display_name=payload.display_name,
        model_type=payload.model_type, version_label=payload.version_label, origin=payload.origin,
        artifact_ref=payload.artifact_ref, tasks=payload.tasks, artifact_digest=payload.artifact_digest,
        config=payload.config, base_model_key=payload.base_model_key, notes=payload.notes))
    return {"id": str(v.id), "status": v.status.value}


@router.post("/versions/{version_id}/transition")
async def transition(version_id: uuid.UUID, payload: TransitionRequest, admin: User = _admin(),
                     db: AsyncSession = Depends(get_db)) -> dict:
    v = await _guard(reg.transition_version(
        db, version_id=version_id, to_status=payload.to_status, actor=admin, reason=payload.reason,
        evaluation_run_id=payload.evaluation_run_id, run_verdict_pass=payload.run_verdict_pass,
        run_reviewer_confirmed=payload.run_reviewer_confirmed))
    return {"id": str(v.id), "status": v.status.value}


@router.post("/baseline/bootstrap", status_code=status.HTTP_201_CREATED)
async def bootstrap_baseline(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    """Registers the model that is ALREADY serving as ACTIVE baseline (decision D-1). Not evaluated."""
    tag = get_settings().ollama_chat_model
    digest = await reg.fetch_ollama_digest(tag)
    if not digest:
        raise HTTPException(status_code=503, detail={"code": "digest_unavailable",
                                                     "message": "Không đọc được digest của model từ Ollama."})
    v = await _guard(reg.bootstrap_baseline(db, actor=admin, installed_digest=digest))
    return {"id": str(v.id), "status": v.status.value, "evaluationStatus": v.evaluation_status.value}


@router.get("/tasks")
async def list_tasks(_: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await admin_svc.list_tasks(db)


@router.post("/bindings", status_code=status.HTTP_201_CREATED)
async def create_binding(payload: CreateBindingRequest, admin: User = _admin(),
                         db: AsyncSession = Depends(get_db)) -> dict:
    b = await _guard(admin_svc.create_binding(
        db, actor=admin, task=payload.task, version_id=payload.version_id,
        selectable_by_students=payload.selectable_by_students,
        selectable_by_teachers=payload.selectable_by_teachers, reason=payload.reason))
    return {"id": str(b.id), "optionId": b.public_option_id}


@router.post("/bindings/{binding_id}/deactivate")
async def deactivate_binding(binding_id: uuid.UUID, payload: DeactivateBindingRequest, admin: User = _admin(),
                             db: AsyncSession = Depends(get_db)) -> dict:
    b = await _guard(admin_svc.deactivate_binding(db, actor=admin, binding_id=binding_id, reason=payload.reason))
    return {"id": str(b.id), "active": b.active}


@router.patch("/bindings/{binding_id}/audience")
async def set_audience(binding_id: uuid.UUID, payload: AudienceRequest, admin: User = _admin(),
                       db: AsyncSession = Depends(get_db)) -> dict:
    b = await _guard(admin_svc.set_audience(
        db, actor=admin, binding_id=binding_id, selectable_by_students=payload.selectable_by_students,
        selectable_by_teachers=payload.selectable_by_teachers, reason=payload.reason))
    return {"id": str(b.id), "selectableByStudents": b.selectable_by_students,
            "selectableByTeachers": b.selectable_by_teachers}


@router.put("/tasks/{task}/recommended")
async def set_recommended(task: AiTask, payload: RecommendedRequest, admin: User = _admin(),
                          db: AsyncSession = Depends(get_db)) -> dict:
    b = await _guard(admin_svc.set_recommended(db, actor=admin, task=task, binding_id=payload.binding_id, reason=payload.reason))
    return {"bindingId": str(b.id), "isRecommended": b.is_default}


@router.put("/tasks/{task}/resolution-mode")
async def set_resolution_mode(task: AiTask, payload: ResolutionModeRequest, admin: User = _admin(),
                              db: AsyncSession = Depends(get_db)) -> dict:
    c = await _guard(admin_svc.set_resolution_mode(db, actor=admin, task=task, mode=payload.mode, reason=payload.reason))
    return {"task": c.task.value, "resolutionMode": c.resolution_mode.value}


@router.put("/tasks/{task}/fallback")
async def set_fallback(task: AiTask, payload: FallbackRequest, admin: User = _admin(),
                       db: AsyncSession = Depends(get_db)) -> dict:
    c = await _guard(admin_svc.set_fallback(
        db, actor=admin, task=task, policy=payload.policy, fallback_version_id=payload.fallback_version_id,
        reason=payload.reason))
    return {"task": c.task.value, "fallbackPolicy": c.fallback_policy.value}


@router.get("/audit-logs")
async def audit_logs(entity_type: str | None = Query(default=None, pattern="^(binding|task_config)$"),
                     entity_id: str | None = Query(default=None, max_length=64),
                     limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                     _: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await admin_svc.list_audit_logs(db, entity_type=entity_type, entity_id=entity_id, limit=limit, offset=offset)
