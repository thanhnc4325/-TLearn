"""Model Registry DB operations (SMS-PRE-1). Thin layer over `lifecycle`: every state change
writes exactly one `AiModelStatusEvent` in the SAME transaction.

NOT wired into any request path yet and NOT usable until the registry migration has been
approved and applied. Tutor / Writing / Speaking / Partner keep using
`settings.ollama_chat_model` via the shared singleton (all task configs default to `settings`).
"""

import re
import secrets
import uuid

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.ai_registry import (
    AiModel,
    AiModelStatusEvent,
    AiModelTaskBinding,
    AiModelTaskConfig,
    AiModelVersion,
    AiModelVersionTask,
)
from app.models.enums import (
    AiEvaluationStatus,
    AiModelOrigin,
    AiModelStatus,
    AiModelType,
    AiProvider,
    AiResolutionMode,
    AiTask,
)
from app.models.user import User
from app.services.ai.model_registry import lifecycle
from app.services.ai.model_registry.lifecycle import Facts, TransitionError, canonical_sha256

_SLUG = re.compile(r"[^a-z0-9]+")


def slugify(tag: str) -> str:
    return _SLUG.sub("-", tag.lower()).strip("-")[:100] or "model"


async def fetch_ollama_digest(tag: str, *, base_url: str | None = None, timeout: float = 5.0) -> str | None:
    """Digest of `tag` as currently installed in Ollama (`/api/tags` exposes `digest`), or None
    if Ollama is unreachable / the tag is not installed. Read-only."""
    base = (base_url or get_settings().ollama_chat_base_url).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{base}/api/tags")
        resp.raise_for_status()
        for m in resp.json().get("models", []):
            if m.get("name") == tag or m.get("model") == tag:
                return m.get("digest")
    except (httpx.HTTPError, ValueError):
        return None
    return None


async def seed_task_configs(db: AsyncSession) -> int:
    """Ensures one `settings`-mode row per task (== today's behaviour). Idempotent."""
    existing = set((await db.scalars(select(AiModelTaskConfig.task))).all())
    added = 0
    for task in AiTask:
        if task not in existing:
            db.add(AiModelTaskConfig(task=task, resolution_mode=AiResolutionMode.SETTINGS))
            added += 1
    await db.commit()
    return added


def _event(version_id: uuid.UUID, payload: dict) -> AiModelStatusEvent:
    return AiModelStatusEvent(version_id=version_id, **payload)


async def register_version(
    db: AsyncSession,
    *,
    actor: User,
    model_key: str,
    display_name: str,
    model_type: AiModelType,
    version_label: str,
    origin: AiModelOrigin,
    artifact_ref: str,
    tasks: list[AiTask],
    artifact_digest: str | None = None,
    artifact_sha256: str | None = None,
    config: dict | None = None,
    base_model_key: str | None = None,
    dataset_version_ref: uuid.UUID | None = None,
    training_run_ref: uuid.UUID | None = None,
    notes: str | None = None,
) -> AiModelVersion:
    if actor.role.value != "admin":
        raise TransitionError("admin_required", "Chỉ Admin được đăng ký model.")
    if not tasks:
        raise TransitionError("tasks_required", "Phải khai báo ít nhất một task tương thích.")
    config = config or {}

    model = await db.scalar(select(AiModel).where(AiModel.key == model_key))
    if model is None:
        base_id = None
        if model_type != AiModelType.BASE:
            if not base_model_key:
                raise TransitionError("base_required", "Model fine-tuned/adapter cần base model.")
            base = await db.scalar(select(AiModel).where(AiModel.key == base_model_key))
            if base is None:
                raise TransitionError("base_not_found", "Không tìm thấy base model.")
            base_id = base.id
        model = AiModel(
            key=model_key,
            display_name=display_name,
            provider=AiProvider.OLLAMA,
            model_type=model_type,
            base_model_id=base_id,
            created_by=actor.id,
        )
        db.add(model)
        await db.flush()

    config_sha = canonical_sha256(config)
    version = AiModelVersion(
        model_id=model.id,
        version_label=version_label,
        provider=AiProvider.OLLAMA,
        origin=origin,
        artifact_ref=artifact_ref,
        artifact_digest=artifact_digest,
        artifact_sha256=artifact_sha256,
        config=config,
        config_sha256=config_sha,
        dataset_version_ref=dataset_version_ref,
        training_run_ref=training_run_ref,
        status=AiModelStatus.REGISTERED,
        evaluation_status=AiEvaluationStatus.NOT_EVALUATED,
        fingerprint=lifecycle.compute_fingerprint(
            provider=AiProvider.OLLAMA.value,
            artifact_ref=artifact_ref,
            artifact_digest=artifact_digest,
            artifact_sha256=artifact_sha256,
            config_sha256=config_sha,
            model_key=model_key,
            dataset_version_ref=dataset_version_ref,
            training_run_ref=training_run_ref,
        ),
        bootstrap=False,
        is_baseline=False,
        registered_by=actor.id,
        notes=notes,
    )
    db.add(version)
    await db.flush()
    for t in set(tasks):
        db.add(AiModelVersionTask(version_id=version.id, task=t))
    db.add(
        _event(
            version.id,
            {
                "from_status": None,
                "to_status": AiModelStatus.REGISTERED,
                "actor_user_id": actor.id,
                "reason": "registered",
            },
        )
    )
    await db.commit()
    return version


async def _facts(db: AsyncSession, version: AiModelVersion, **overrides) -> Facts:
    bindings = await db.scalar(
        select(func.count())
        .select_from(AiModelTaskBinding)
        .where(AiModelTaskBinding.version_id == version.id, AiModelTaskBinding.active.is_(True))
    )
    tasks = (
        await db.scalars(
            select(AiModelVersionTask.task).where(AiModelVersionTask.version_id == version.id)
        )
    ).all()
    base = dict(
        status=version.status,
        origin=version.origin,
        bootstrap=version.bootstrap,
        passed_run_id=version.passed_run_id,
        active_binding_count=int(bindings or 0),
        declared_tasks=frozenset(t.value for t in tasks),
    )
    base.update(overrides)
    return Facts(**base)


async def transition_version(
    db: AsyncSession,
    *,
    version_id: uuid.UUID,
    to_status: AiModelStatus,
    actor: User | None,
    reason: str | None = None,
    evaluation_run_id: uuid.UUID | None = None,
    run_verdict_pass: bool = False,
    run_reviewer_confirmed: bool = False,
    verify_digest: bool = True,
) -> AiModelVersion:
    """Row-locks the version, validates, mutates, appends the audit event, commits."""
    version = await db.scalar(
        select(AiModelVersion).where(AiModelVersion.id == version_id).with_for_update()
    )
    if version is None:
        raise TransitionError("not_found", "Không tìm thấy phiên bản model.")

    digest_ok: bool | None = None
    rule = lifecycle.TRANSITIONS.get((version.status, to_status))
    if rule is not None and rule.needs_digest and verify_digest:
        current = await fetch_ollama_digest(version.artifact_ref)
        digest_ok = bool(current) and (
            version.artifact_digest is None or current == version.artifact_digest
        )
        if not digest_ok:
            digest_ok = False

    facts = await _facts(
        db,
        version,
        evaluation_run_id=evaluation_run_id,
        run_verdict_pass=run_verdict_pass,
        run_reviewer_confirmed=run_reviewer_confirmed,
        digest_verified=digest_ok,
    )
    payload = lifecycle.apply_transition(
        version,
        facts,
        to_status,
        actor_user_id=actor.id if actor else None,
        actor_is_admin=bool(actor and actor.role.value == "admin"),
        reason=reason,
    )
    db.add(_event(version.id, payload))
    await db.commit()
    return version


async def bootstrap_baseline(db: AsyncSession, *, actor: User, installed_digest: str) -> AiModelVersion:
    """Decision D-1: registers the model that is ALREADY serving (`settings.ollama_chat_model`)
    as the ACTIVE baseline. It is NOT evaluated and is never reported as having passed
    evaluation. Does not change any task's resolution mode (they stay on `settings`).

    Day 5M (R-02): the database refuses the INSERT unless an operator has recorded an open
    bootstrap authorization for exactly this model key, artifact reference and digest (written by
    a role the application does not hold). The acting Admin is the AUTHENTICATED principal the
    caller passes in; it is re-verified against the database inside this transaction (row locked
    FOR SHARE, so a concurrent demotion waits) and handed to the database as the
    transaction-local setting `app.actor_id`, where the consume trigger checks it again."""
    if actor.role.value != "admin":
        raise TransitionError("admin_required", "Chỉ Admin được bootstrap baseline.")
    tag = get_settings().ollama_chat_model
    if not installed_digest:
        raise TransitionError("digest_required", "Cần digest hiện tại của model từ Ollama.")
    # the role may have changed since the request was authenticated: ask the database, in this transaction
    current = (await db.execute(select(User.role, User.is_active).where(User.id == actor.id).with_for_update(read=True))).one_or_none()
    if current is None or current.role.value != "admin" or not current.is_active:
        raise TransitionError("admin_required", "Chỉ Admin được bootstrap baseline.")
    if await db.scalar(select(AiModelVersion.id).where(AiModelVersion.bootstrap.is_(True))):
        raise TransitionError("already_bootstrapped", "Baseline đã được bootstrap.")
    await db.execute(text("SELECT set_config('app.actor_id', :actor, true)"), {"actor": str(actor.id)})

    config = {"think": False}  # current production default; unchanged
    model = AiModel(
        key=slugify(tag),
        display_name=tag,
        provider=AiProvider.OLLAMA,
        model_type=AiModelType.BASE,
        created_by=actor.id,
        description="Baseline đang phục vụ (bootstrap, chưa qua Evaluation).",
    )
    db.add(model)
    await db.flush()
    config_sha = canonical_sha256(config)
    version = AiModelVersion(
        model_id=model.id,
        version_label="baseline",
        provider=AiProvider.OLLAMA,
        origin=AiModelOrigin.EXTERNAL_PULL,
        artifact_ref=tag,
        artifact_digest=installed_digest,
        config=config,
        config_sha256=config_sha,
        status=AiModelStatus.ACTIVE,
        evaluation_status=AiEvaluationStatus.NOT_EVALUATED,
        bootstrap=True,
        is_baseline=True,
        fingerprint=lifecycle.compute_fingerprint(
            provider=AiProvider.OLLAMA.value,
            artifact_ref=tag,
            artifact_digest=installed_digest,
            artifact_sha256=None,
            config_sha256=config_sha,
            model_key=model.key,
        ),
        registered_by=actor.id,
    )
    db.add(version)
    try:
        await db.flush()
    except DBAPIError as exc:
        # the R-02 trigger (no open authorization / actor not an active Admin) or the baseline guard refused the insert
        await db.rollback()
        if "bootstrap" in str(exc.orig).lower():
            raise TransitionError("bootstrap_not_authorized", "Chưa có bootstrap authorization khớp (model, artifact, digest) do operator tạo.") from exc
        raise
    for t in AiTask:
        db.add(AiModelVersionTask(version_id=version.id, task=t))
    db.add(
        _event(
            version.id,
            {
                "from_status": None,
                "to_status": AiModelStatus.ACTIVE,
                "actor_user_id": actor.id,
                "reason": "bootstrap baseline (already serving; NOT evaluated)",
            },
        )
    )
    await db.commit()
    return version


def new_public_option_id() -> str:
    return "opt_" + secrets.token_urlsafe(24)
