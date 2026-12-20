"""Admin operations on Registry bindings / recommended model / task configuration (SMS-PRE-1 admin
layer). Every mutation: Admin only, validated against the lifecycle rules, and audited by the DB
triggers of migration e6c4f8b02d37 (actor + reason are passed via transaction-local settings).

Nothing here changes which model actually serves a request: the resolver that would read these
rows is SMS-B and does not exist yet; `settings.ollama_chat_model` and the shared singleton are
untouched.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_registry import (
    AiModel,
    AiModelStatusEvent,
    AiModelTaskBinding,
    AiModelTaskConfig,
    AiModelVersion,
    AiModelVersionTask,
)
from app.models.enums import (
    AiFallbackPolicy,
    AiModelOrigin,
    AiModelStatus,
    AiResolutionMode,
    AiTask,
)
from app.models.user import User
from app.services.ai.model_registry.lifecycle import TransitionError
from app.services.ai.model_registry.service import new_public_option_id

# Per the approved decisions, only Speaking Submission may leave the legacy `settings` path in SMS-B;
# Tutor / Writing / Speaking Partner need their own phase.
REGISTRY_MODE_ALLOWED_TASKS = frozenset({AiTask.SPEAKING_SUBMISSION_EVAL})


def _admin(u: User) -> None:
    if u.role.value != "admin":
        raise TransitionError("admin_required", "Chỉ Admin được thực hiện thao tác này.")


async def _audit_context(db: AsyncSession, actor: User, reason: str | None) -> None:
    """Transaction-local settings read by the audit trigger."""
    await db.execute(text("SELECT set_config('app.actor_id', :a, true), set_config('app.audit_reason', :r, true)"),
                     {"a": str(actor.id), "r": (reason or "")})


async def _version_tasks(db: AsyncSession, version_id: uuid.UUID) -> set[AiTask]:
    return set((await db.scalars(select(AiModelVersionTask.task).where(AiModelVersionTask.version_id == version_id))).all())


async def create_binding(db: AsyncSession, *, actor: User, task: AiTask, version_id: uuid.UUID,
                         selectable_by_students: bool = False, selectable_by_teachers: bool = False,
                         reason: str | None = None) -> AiModelTaskBinding:
    _admin(actor)
    v = await db.get(AiModelVersion, version_id)
    if v is None:
        raise TransitionError("not_found", "Không tìm thấy phiên bản model.")
    if v.origin == AiModelOrigin.TRAINING_CHECKPOINT:
        raise TransitionError("checkpoint_not_servable", "Checkpoint đang training không thể gắn vào task phục vụ.")
    if v.status not in (AiModelStatus.APPROVED, AiModelStatus.ACTIVE):
        raise TransitionError("version_not_approved", "Chỉ phiên bản đã APPROVED/ACTIVE mới được gắn binding.")
    if task not in await _version_tasks(db, version_id):
        raise TransitionError("task_not_declared", "Phiên bản chưa khai báo tương thích với task này.")
    if await db.scalar(select(AiModelTaskBinding.id).where(
            AiModelTaskBinding.task == task, AiModelTaskBinding.version_id == version_id, AiModelTaskBinding.active.is_(True))):
        raise TransitionError("binding_exists", "Đã có binding đang hoạt động cho phiên bản này.")
    await _audit_context(db, actor, reason)
    b = AiModelTaskBinding(public_option_id=new_public_option_id(), task=task, version_id=version_id,
                           is_default=False, selectable_by_students=selectable_by_students,
                           selectable_by_teachers=selectable_by_teachers, active=True, created_by=actor.id)
    db.add(b)
    await db.commit()
    return b


async def _binding(db: AsyncSession, binding_id: uuid.UUID) -> AiModelTaskBinding:
    b = await db.scalar(select(AiModelTaskBinding).where(AiModelTaskBinding.id == binding_id).with_for_update())
    if b is None:
        raise TransitionError("not_found", "Không tìm thấy binding.")
    return b


async def deactivate_binding(db: AsyncSession, *, actor: User, binding_id: uuid.UUID, reason: str) -> AiModelTaskBinding:
    _admin(actor)
    if not (reason or "").strip():
        raise TransitionError("reason_required", "Cần ghi lý do.")
    b = await _binding(db, binding_id)
    if not b.active:
        raise TransitionError("already_inactive", "Binding đã bị vô hiệu.")
    await _audit_context(db, actor, reason)
    b.active, b.is_default = False, False
    b.deactivated_at, b.deactivated_by = datetime.now(UTC), actor.id
    await db.commit()
    return b


async def set_audience(db: AsyncSession, *, actor: User, binding_id: uuid.UUID, selectable_by_students: bool,
                       selectable_by_teachers: bool, reason: str | None = None) -> AiModelTaskBinding:
    _admin(actor)
    b = await _binding(db, binding_id)
    if not b.active:
        raise TransitionError("binding_inactive", "Binding không còn hoạt động.")
    await _audit_context(db, actor, reason)
    b.selectable_by_students, b.selectable_by_teachers = selectable_by_students, selectable_by_teachers
    await db.commit()
    return b


async def set_recommended(db: AsyncSession, *, actor: User, task: AiTask, binding_id: uuid.UUID,
                          reason: str) -> AiModelTaskBinding:
    """Marks ONE binding as the recommended model of a task ("(Khuyến nghị)"). The previous
    recommendation is unset in the same transaction. Only a version that is ACTIVE can be recommended."""
    _admin(actor)
    if not (reason or "").strip():
        raise TransitionError("reason_required", "Cần ghi lý do khi đổi model khuyến nghị.")
    b = await _binding(db, binding_id)
    if b.task != task or not b.active:
        raise TransitionError("binding_mismatch", "Binding không thuộc task này hoặc không còn hoạt động.")
    v = await db.get(AiModelVersion, b.version_id)
    if v.status != AiModelStatus.ACTIVE:
        raise TransitionError("version_not_active", "Chỉ phiên bản ACTIVE mới được đặt làm khuyến nghị.")
    await _audit_context(db, actor, reason)
    current = await db.scalar(select(AiModelTaskBinding).where(
        AiModelTaskBinding.task == task, AiModelTaskBinding.is_default.is_(True), AiModelTaskBinding.active.is_(True)).with_for_update())
    if current is not None and current.id != b.id:
        current.is_default = False
        await db.flush()  # the partial unique index allows one default per task
    b.is_default = True
    await db.commit()
    return b


async def _config(db: AsyncSession, task: AiTask) -> AiModelTaskConfig:
    c = await db.scalar(select(AiModelTaskConfig).where(AiModelTaskConfig.task == task).with_for_update())
    if c is None:
        raise TransitionError("not_found", "Task chưa có cấu hình (migration/seed chưa áp dụng?).")
    return c


async def set_resolution_mode(db: AsyncSession, *, actor: User, task: AiTask, mode: AiResolutionMode,
                              reason: str) -> AiModelTaskConfig:
    _admin(actor)
    if not (reason or "").strip():
        raise TransitionError("reason_required", "Cần ghi lý do.")
    c = await _config(db, task)
    if mode == AiResolutionMode.REGISTRY:
        if task not in REGISTRY_MODE_ALLOWED_TASKS:
            raise TransitionError("task_not_allowed", "Chỉ Speaking Submission được chuyển sang Registry ở giai đoạn này.")
        rec = await db.scalar(select(AiModelTaskBinding).where(
            AiModelTaskBinding.task == task, AiModelTaskBinding.is_default.is_(True), AiModelTaskBinding.active.is_(True)))
        if rec is None or (await db.get(AiModelVersion, rec.version_id)).status != AiModelStatus.ACTIVE:
            raise TransitionError("no_recommended_model", "Cần một model khuyến nghị ACTIVE trước khi chuyển sang Registry.")
    await _audit_context(db, actor, reason)
    c.resolution_mode, c.updated_by, c.updated_at = mode, actor.id, datetime.now(UTC)
    await db.commit()
    return c


async def set_fallback(db: AsyncSession, *, actor: User, task: AiTask, policy: AiFallbackPolicy,
                       fallback_version_id: uuid.UUID | None, reason: str) -> AiModelTaskConfig:
    """Fallback is OFF (`none`) by default. Enabling it needs an explicit designated ACTIVE version
    compatible with the task and different from the recommended one; every change is audited."""
    _admin(actor)
    if not (reason or "").strip():
        raise TransitionError("reason_required", "Cần ghi lý do khi đổi chính sách fallback.")
    c = await _config(db, task)
    if policy == AiFallbackPolicy.NONE:
        fallback_version_id = None
    else:
        if fallback_version_id is None:
            raise TransitionError("fallback_version_required", "Cần chỉ định phiên bản fallback.")
        v = await db.get(AiModelVersion, fallback_version_id)
        if v is None or v.status != AiModelStatus.ACTIVE or v.origin == AiModelOrigin.TRAINING_CHECKPOINT:
            raise TransitionError("fallback_not_active", "Phiên bản fallback phải ACTIVE.")
        if task not in await _version_tasks(db, fallback_version_id):
            raise TransitionError("task_not_declared", "Phiên bản fallback chưa khai báo tương thích task này.")
        rec = await db.scalar(select(AiModelTaskBinding).where(
            AiModelTaskBinding.task == task, AiModelTaskBinding.is_default.is_(True), AiModelTaskBinding.active.is_(True)))
        if rec is not None and rec.version_id == fallback_version_id:
            raise TransitionError("fallback_same_as_recommended", "Fallback không được trùng với model khuyến nghị.")
    await _audit_context(db, actor, reason)
    c.fallback_policy, c.fallback_version_id = policy, fallback_version_id
    c.updated_by, c.updated_at = actor.id, datetime.now(UTC)
    await db.commit()
    return c


# ---- read models for the API ---------------------------------------------------------------------


async def list_models(db: AsyncSession) -> list[dict]:
    models = (await db.scalars(select(AiModel).order_by(AiModel.created_at))).all()
    out = []
    for m in models:
        versions = (await db.scalars(select(AiModelVersion).where(AiModelVersion.model_id == m.id).order_by(AiModelVersion.registered_at))).all()
        out.append({"id": str(m.id), "key": m.key, "display_name": m.display_name, "provider": m.provider.value,
                    "model_type": m.model_type.value,
                    "versions": [{"id": str(v.id), "label": v.version_label, "status": v.status.value,
                                  "evaluation_status": v.evaluation_status.value, "origin": v.origin.value,
                                  "bootstrap": v.bootstrap, "is_baseline": v.is_baseline} for v in versions]})
    return out


async def version_detail(db: AsyncSession, version_id: uuid.UUID) -> dict:
    v = await db.get(AiModelVersion, version_id)
    if v is None:
        raise TransitionError("not_found", "Không tìm thấy phiên bản model.")
    events = (await db.scalars(select(AiModelStatusEvent).where(AiModelStatusEvent.version_id == version_id).order_by(AiModelStatusEvent.created_at))).all()
    tasks = sorted(t.value for t in await _version_tasks(db, version_id))
    return {"id": str(v.id), "model_id": str(v.model_id), "label": v.version_label, "status": v.status.value,
            "evaluation_status": v.evaluation_status.value, "origin": v.origin.value, "provider": v.provider.value,
            "artifact_ref": v.artifact_ref, "artifact_digest": v.artifact_digest, "fingerprint": v.fingerprint,
            "config": v.config, "tasks": tasks, "bootstrap": v.bootstrap, "is_baseline": v.is_baseline,
            "approved_at": v.approved_at, "disabled_reason": v.disabled_reason,
            "events": [{"from": e.from_status.value if e.from_status else None, "to": e.to_status.value,
                        "actor": str(e.actor_user_id) if e.actor_user_id else None, "reason": e.reason,
                        "at": e.created_at} for e in events]}


async def list_tasks(db: AsyncSession) -> list[dict]:
    cfgs = (await db.scalars(select(AiModelTaskConfig).order_by(AiModelTaskConfig.task))).all()
    out = []
    for c in cfgs:
        bs = (await db.scalars(select(AiModelTaskBinding).where(AiModelTaskBinding.task == c.task).order_by(AiModelTaskBinding.created_at))).all()
        out.append({"task": c.task.value, "resolution_mode": c.resolution_mode.value,
                    "fallback_policy": c.fallback_policy.value,
                    "fallback_version_id": str(c.fallback_version_id) if c.fallback_version_id else None,
                    "bindings": [{"id": str(b.id), "option_id": b.public_option_id, "version_id": str(b.version_id),
                                  "active": b.active, "is_recommended": b.is_default,
                                  "selectable_by_students": b.selectable_by_students,
                                  "selectable_by_teachers": b.selectable_by_teachers} for b in bs]})
    return out


async def list_audit_logs(db: AsyncSession, *, entity_type: str | None = None, entity_id: str | None = None,
                          limit: int = 50, offset: int = 0) -> list[dict]:
    q = "SELECT id, entity_type, entity_id, action, actor_user_id, before, after, changed_fields, reason, created_at FROM ai_model_audit_logs WHERE 1=1"
    params: dict = {"lim": min(max(limit, 1), 200), "off": max(offset, 0)}
    if entity_type:
        q += " AND entity_type = :et"
        params["et"] = entity_type
    if entity_id:
        q += " AND entity_id = :eid"
        params["eid"] = entity_id
    rows = (await db.execute(text(q + " ORDER BY created_at DESC, id LIMIT :lim OFFSET :off"), params)).mappings().all()
    return [{**dict(r), "id": str(r["id"]), "actor_user_id": str(r["actor_user_id"]) if r["actor_user_id"] else None} for r in rows]
