"""Read-only runtime view of the model registry for one AI task (production program, Phase 1 slice 2).

Reads ai_model_task_bindings -> ai_model_versions -> ai_models and the task's resolution mode / fallback policy, and turns them into
`OptionFacts` for `app.services.ai.model_selection`. It NEVER writes, never activates anything, never calls an inference endpoint
(the only network call is the injected digest probe, default `fetch_ollama_digest`, i.e. Ollama `/api/tags`).

Nothing in the application imports this module yet; with the registry feature off the legacy singleton path is untouched.
"""

import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_registry import AiModel, AiModelTaskBinding, AiModelTaskConfig, AiModelVersion
from app.models.enums import AiEvaluationStatus, AiFallbackPolicy, AiModelOrigin, AiResolutionMode, AiTask
from app.services.ai.model_registry.service import fetch_ollama_digest
from app.services.ai.model_selection import OptionFacts

DigestFn = Callable[[str], Awaitable[str | None]]
ContractFn = Callable[[Any], bool]


class DigestProbe:
    """Per-instance TTL cache around a digest lookup. A failed lookup (None) is cached only briefly so a recovered provider is noticed quickly,
    and a disabled/changed model takes effect within `ttl` seconds (the worker revalidates with a fresh probe, ttl=0)."""

    def __init__(self, fn: DigestFn = fetch_ollama_digest, *, ttl: float = 30.0, failure_ttl: float = 3.0, clock: Callable[[], float] = time.monotonic) -> None:
        self._fn, self._ttl, self._fail_ttl, self._clock = fn, ttl, failure_ttl, clock
        self._cache: dict[str, tuple[float, str | None]] = {}

    async def __call__(self, tag: str) -> str | None:
        now = self._clock()
        hit = self._cache.get(tag)
        if hit is not None and now < hit[0]:
            return hit[1]
        value = await self._fn(tag)
        self._cache[tag] = (now + (self._ttl if value else self._fail_ttl), value)
        return value


def baseline_only_contract_checker(version: Any) -> bool:
    """Conservative default: the legacy baseline keeps the existing production path (no serving contract needed); every other version needs a
    typed serving contract whose hashes match the code - that module does not exist yet, so they are NOT compatible. Safe by default."""
    return bool(getattr(version, "is_baseline", False))


@dataclass(frozen=True)
class TaskResolution:
    task: AiTask
    resolution_mode: AiResolutionMode
    fallback_policy: AiFallbackPolicy
    facts: list[OptionFacts]


def facts_from_rows(
    rows: Iterable[tuple[Any, Any, Any]], *, installed_digests: dict[str, str | None], contract_checker: ContractFn = baseline_only_contract_checker
) -> list[OptionFacts]:
    """Pure mapping (binding, version, model) -> OptionFacts. `installed_digests` is keyed by the version's artifact_ref (provider tag)."""
    out: list[OptionFacts] = []
    for binding, version, model in rows:
        out.append(
            OptionFacts(
                option_id=binding.public_option_id,
                display_name=model.display_name,
                version_id=str(version.id),
                status=version.status,
                origin=version.origin,
                is_baseline=bool(version.is_baseline),
                binding_active=bool(binding.active),
                is_default=bool(binding.is_default),
                selectable_by_students=bool(binding.selectable_by_students),
                selectable_by_teachers=bool(binding.selectable_by_teachers),
                registered_digest=version.artifact_digest,
                installed_digest=installed_digests.get(version.artifact_ref),
                contract_valid=bool(contract_checker(version)),
                is_training_checkpoint=version.origin == AiModelOrigin.TRAINING_CHECKPOINT,
                evaluation_passed=bool(version.is_baseline) or version.evaluation_status == AiEvaluationStatus.PASSED,
                serving_enabled=True,
                model_key=model.key,
                version_label=version.version_label,
                artifact_ref=version.artifact_ref,
                config_sha256=version.config_sha256,
            )
        )
    return out


async def load_task_resolution(
    db: AsyncSession, task: AiTask, *, digest_probe: DigestFn | None = None, contract_checker: ContractFn = baseline_only_contract_checker
) -> TaskResolution:
    """One read-only round trip for the bindings plus one digest probe per distinct artifact tag. Raises LookupError when the task has no config row."""
    cfg = await db.get(AiModelTaskConfig, task)
    if cfg is None:
        raise LookupError(f"no ai_model_task_configs row for task {task}")
    result = await db.execute(
        select(AiModelTaskBinding, AiModelVersion, AiModel)
        .join(AiModelVersion, AiModelVersion.id == AiModelTaskBinding.version_id)
        .join(AiModel, AiModel.id == AiModelVersion.model_id)
        .where(AiModelTaskBinding.task == task)
        .order_by(AiModelTaskBinding.public_option_id)
    )
    rows = result.all()
    probe = digest_probe or DigestProbe()
    installed = {tag: await probe(tag) for tag in sorted({v.artifact_ref for _, v, _ in rows})}
    return TaskResolution(task, cfg.resolution_mode, cfg.fallback_policy, facts_from_rows(rows, installed_digests=installed, contract_checker=contract_checker))
