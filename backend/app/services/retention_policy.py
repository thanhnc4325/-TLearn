"""Retention eligibility (production program, Phase 10). PURE and NON-DESTRUCTIVE: it decides and reports; it never deletes, anonymises or updates anything.

Owner-approved design targets: speaking AUDIO 90 days, EVALUATION HISTORY 1 year (365 days). Both are configurable (AUDIO_RETENTION_DAYS, EVALUATION_RETENTION_DAYS) and
the whole feature stays a dry-run report: any real cleanup is a separate, reviewed operation that needs its own approval (gate G12).

Rules (each covered by tests/unit/test_retention_policy.py):
  * an item is expired when now >= created_at + N days (the boundary instant itself is expired); all timestamps must be timezone-aware and are compared in UTC;
  * a legal/dispute hold, or a training-consent sample, is never reported as eligible (those follow their own policy);
  * audio eligibility and evaluation-history eligibility are independent; an evaluation record is never "deleted" - eligibility for it means "eligible for the
    separately designed anonymisation", which keeps model identity, digest, prompt/contract hashes, correlation id and timestamps (the immutable audit metadata);
  * invalid configuration (non-positive or absurd days) is refused instead of silently falling back.
"""

import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

DEFAULT_AUDIO_DAYS = 90
DEFAULT_EVALUATION_DAYS = 365
MAX_DAYS = 3650

# fields that an anonymisation of an expired evaluation may blank, and the audit metadata that must always survive
ANONYMISABLE_FIELDS = ("evaluation", "error")
IMMUTABLE_AUDIT_FIELDS = (
    "id", "submission_id", "user_id", "run_kind", "correlation_id", "model_option_id", "requested_model_version_id", "actual_model_ref", "actual_model_digest",
    "actual_model_version_id", "prompt_profile", "prompt_hash", "schema_hash", "serving_contract_hash", "fallback_used", "quota_charged", "quota_refunded",
    "status", "created_at", "completed_at",
)


class RetentionConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RetentionConfig:
    audio_days: int = DEFAULT_AUDIO_DAYS
    evaluation_days: int = DEFAULT_EVALUATION_DAYS

    def __post_init__(self) -> None:
        for name, value in (("audio_days", self.audio_days), ("evaluation_days", self.evaluation_days)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_DAYS:
                raise RetentionConfigError(f"{name} must be an integer between 1 and {MAX_DAYS}, got {value!r}")


def config_from_env(environ: dict[str, str] | None = None) -> RetentionConfig:
    env = os.environ if environ is None else environ

    def read(name: str, default: int) -> int:
        raw = env.get(name)
        if raw is None or raw.strip() == "":
            return default
        try:
            return int(raw)
        except ValueError as exc:
            raise RetentionConfigError(f"{name} must be an integer, got {raw!r}") from exc

    return RetentionConfig(read("AUDIO_RETENTION_DAYS", DEFAULT_AUDIO_DAYS), read("EVALUATION_RETENTION_DAYS", DEFAULT_EVALUATION_DAYS))


def _utc(value: datetime, what: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware")
    return value.astimezone(UTC)


def expires_at(created_at: datetime, days: int) -> datetime:
    return _utc(created_at, "created_at") + timedelta(days=days)


def is_expired(created_at: datetime, days: int, now: datetime) -> bool:
    return _utc(now, "now") >= expires_at(created_at, days)


@dataclass(frozen=True)
class Item:
    item_id: str
    created_at: datetime
    hold: bool = False                 # legal/dispute hold
    training_consent: bool = False     # follows the training-consent policy instead


def eligible(items: Iterable[Item], days: int, now: datetime) -> list[str]:
    return sorted(i.item_id for i in items if not i.hold and not i.training_consent and is_expired(i.created_at, days, now))


def dry_run_report(*, audio: Iterable[Item], evaluations: Iterable[Item], now: datetime, cfg: RetentionConfig | None = None) -> dict:
    """Counts and ids only. `destructive_actions` is always 0: this function has no way to change anything."""
    cfg = cfg or RetentionConfig()
    audio, evaluations = list(audio), list(evaluations)
    a, e = eligible(audio, cfg.audio_days, now), eligible(evaluations, cfg.evaluation_days, now)
    return {
        "generatedAt": _utc(now, "now").isoformat(),
        "config": {"audioDays": cfg.audio_days, "evaluationDays": cfg.evaluation_days},
        "audio": {"considered": len(audio), "eligibleForAudioDeletion": len(a), "ids": a,
                  "skippedByHold": sum(1 for i in audio if i.hold), "skippedByTrainingConsent": sum(1 for i in audio if i.training_consent and not i.hold)},
        "evaluations": {"considered": len(evaluations), "eligibleForAnonymisation": len(e), "ids": e, "skippedByHold": sum(1 for i in evaluations if i.hold)},
        "preservedAuditFields": list(IMMUTABLE_AUDIT_FIELDS),
        "destructive_actions": 0,
    }
