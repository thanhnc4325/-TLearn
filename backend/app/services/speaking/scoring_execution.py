"""Shared AI-scoring execution (production program, Phase 1 slice 4): ONE path for Student original, Teacher self-score and Teacher re-score.

All side effects are behind small ports so every rule is unit-testable and nothing here needs a database to be verified:
  options  -> registry facts (read-only)               quota -> daily AI quota reserve/refund (existing Redis mechanism)
  factory  -> provider for an eligible option          store -> execution record (speaking_evaluation_runs, needs migration l3h8d0f2a4c6)
  scorer   -> the EXISTING evaluate_speaking (rubric 40/25/20/15 and prompts unchanged), always called with charge_quota=False

Guarantees (each covered by a test in tests/unit/test_scoring_execution.py):
  * the client only supplies an option id; eligibility, identity and badges are server-side (model_selection);
  * an ineligible option fails BEFORE any quota is charged or any run row exists; no silent substitution, no fallback;
  * quota is reserved once (atomic INCR in the existing limiter), refunded once on any failure, and both facts are recorded on the run;
  * a run row pins the serving decision before inference and records the ACTUAL model (ref, digest, version id) when it completes;
  * a re-score only ever writes a NEW run row - this module has no handle on the submission, its evaluation, grades or progress;
  * every execution has its own correlation id.
Not wired into any endpoint or worker yet; with the feature flags off the production path is untouched.
"""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from app.services.ai.chat_provider import ChatProvider
from app.services.ai.model_selection import Audience, OptionFacts, resolve_option
from app.services.speaking.scoring_plausibility import ImplausibleEvaluation, require_plausible

logger = logging.getLogger(__name__)


class RunKind(StrEnum):
    ORIGINAL = "original"
    TEACHER_SELF = "teacher_self"
    TEACHER_RESCORE = "teacher_rescore"


class RunConflict(Exception):
    """The execution record could not be created because an equivalent run is already live (database unique index): a concurrent re-score of the same
    submission by the same teacher, or a second live primary run. Nothing was scored; the quota reservation is returned by the caller's refund path."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ExecutionFailed(Exception):
    """Scoring failed after the run was recorded; `run_id` identifies the failed run, `quota_refunded` says whether the reservation was returned."""

    def __init__(self, message: str, *, run_id: str, correlation_id: str, quota_refunded: bool) -> None:
        super().__init__(message)
        self.run_id, self.correlation_id, self.quota_refunded = run_id, correlation_id, quota_refunded


@dataclass(frozen=True)
class ExecutionRequest:
    kind: RunKind
    audience: Audience
    actor_id: str                       # who initiates (student, teacher, or the re-scoring teacher)
    submission_id: str
    submission_owner_id: str            # the student (original/rescore) or the teacher (self)
    topic: str
    transcript_text: str
    low_confidence_words: list[str]
    option_id: str | None               # the ONLY model-related client input
    quota_user_id: str | None           # whose daily quota is charged (None = not charged); decided by the caller's policy, never by the client
    refund_on_failure: bool = True      # False reproduces the legacy Student path (charged at scoring time, never refunded)
    reference_text: str | None = None   # exact_match_v2 only: the reference sentence the Exact Word Matching part compares with
    scoring_profile: str = "production" # "production" = today's prompt and scoring; anything else selects that prompt profile AND the finalize hook


@dataclass(frozen=True)
class RunHandle:
    run_id: str
    correlation_id: str


@dataclass(frozen=True)
class ActualIdentity:
    model_key: str
    version_id: str
    version_label: str
    artifact_ref: str
    artifact_digest: str
    config_sha256: str
    option_id: str
    fallback_used: bool = False


@dataclass(frozen=True)
class ExecutionResult:
    run: RunHandle
    kind: RunKind
    evaluation: Any                     # SpeakingEvaluation (validated by the scorer)
    identity: ActualIdentity
    quota_charged: bool
    latency_ms: int


class OptionsPort(Protocol):
    async def load(self) -> list[OptionFacts]: ...


class QuotaPort(Protocol):
    async def charge(self, user_id: str) -> str: ...
    async def refund(self, reservation: str) -> bool: ...


class FactoryPort(Protocol):
    def for_option(self, facts: OptionFacts, audience: Audience) -> ChatProvider: ...


class StorePort(Protocol):
    async def create(self, req: ExecutionRequest, chosen: OptionFacts, correlation_id: str, quota_charged: bool) -> RunHandle: ...
    async def complete(self, run: RunHandle, *, req: ExecutionRequest, identity: ActualIdentity, evaluation: Any, latency_ms: int) -> None: ...
    async def fail(self, run: RunHandle, *, error: str, quota_refunded: bool) -> None: ...


Scorer = Callable[..., Awaitable[Any]]


class ScoringExecutionService:
    def __init__(self, *, options: OptionsPort, factory: FactoryPort, quota: QuotaPort, store: StorePort, scorer: Scorer,
                 clock: Callable[[], float] = time.monotonic, new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
                 finalize: Callable[[Any, "ExecutionRequest"], Any] | None = None) -> None:
        self._options, self._factory, self._quota, self._store, self._scorer = options, factory, quota, store, scorer
        self._clock, self._new_id = clock, new_id
        self._finalize = finalize          # builds the authoritative final score from the validated rubric; used only when the request selects a non-production scoring profile

    @staticmethod
    async def _record_attempts(record: Any, run: RunHandle, attempts: list[dict]) -> None:
        """Best-effort and idempotent: an audit-write problem must never change the evaluation outcome, the quota decision or the stored result."""
        if record is None or not attempts:
            return
        try:
            await record(run, attempts)
        except Exception:  # noqa: BLE001
            logger.warning("could not record evaluation attempts for run=%s", run.run_id, exc_info=True)

    async def execute(self, req: ExecutionRequest) -> ExecutionResult:
        # 1. server-side resolution: any SelectionError leaves no quota charge and no run row behind
        chosen = resolve_option(req.option_id, await self._options.load(), req.audience)
        provider = self._factory.for_option(chosen, req.audience)

        # 2. quota: reserved once, atomically, by the existing limiter (a 429 propagates before any run row exists)
        reservation = await self._quota.charge(req.quota_user_id) if req.quota_user_id else None
        state = {"attempted": False, "returned": False}

        async def refund_once(*, before_inference: bool = False) -> bool:
            """Tries to return the reservation at most once; True only when the limiter confirms a unit was given back.
            `before_inference=True` also forces the refund for the legacy Student quota semantics: it is used when nothing usable was produced
            (the run could not be recorded) and when the grade was rejected as implausible BEFORE being stored (owner decision, Master 3)."""
            if reservation is not None and (req.refund_on_failure or before_inference) and not state["attempted"]:
                state["attempted"] = True
                state["returned"] = bool(await self._quota.refund(reservation))
            return state["returned"]

        correlation_id = self._new_id()
        try:
            run = await self._store.create(req, chosen, correlation_id, quota_charged=reservation is not None)
        except BaseException:
            await refund_once(before_inference=True)   # nothing was scored: even the legacy Student semantics never charged for this
            raise

        # 3. inference + validation (the existing, unchanged scorer; it must not charge quota itself)
        started = self._clock()
        attempts: list[dict] = []
        record = getattr(self._store, "record_attempts", None)
        try:
            extra = {} if req.scoring_profile == "production" else {"prompt_profile": req.scoring_profile, "reference_text": req.reference_text}
            if record is not None:
                extra["attempt_log"] = attempts   # Round 10: content-free audit of every model call (initial + the single bounded retry)
            evaluation = await self._scorer(topic=req.topic, transcript_text=req.transcript_text, low_confidence_words=req.low_confidence_words,
                                            user_id=req.quota_user_id or req.actor_id, chat_provider=provider, charge_quota=False, **extra)
            # schema-valid is not the same as plausible: a wrong-scale grade is a failed run (refund, no grade stored), never rescaled
            plausibility = require_plausible(evaluation, req.transcript_text, low_confidence_words=req.low_confidence_words)
            if plausibility.warnings:
                logger.warning("plausibility warning run=%s correlation=%s codes=%s (grade stored unchanged)", run.run_id, correlation_id, ",".join(plausibility.warnings))
            if self._finalize is not None and req.scoring_profile != "production":
                evaluation = self._finalize(evaluation, req)   # AFTER the plausibility guard, which judges the model's rubric exactly as returned
        except BaseException as exc:
            ok = await refund_once(before_inference=isinstance(exc, ImplausibleEvaluation))
            await self._store.fail(run, error=f"{type(exc).__name__}: {exc}"[:500], quota_refunded=ok and reservation is not None)
            await self._record_attempts(record, run, attempts)
            if isinstance(exc, Exception):
                raise ExecutionFailed(str(exc), run_id=run.run_id, correlation_id=run.correlation_id, quota_refunded=ok and reservation is not None) from exc
            raise

        latency_ms = int((self._clock() - started) * 1000)
        identity = ActualIdentity(model_key=chosen.model_key, version_id=chosen.version_id, version_label=chosen.version_label, artifact_ref=chosen.artifact_ref,
                                  artifact_digest=chosen.installed_digest or "", config_sha256=chosen.config_sha256, option_id=chosen.option_id)
        await self._store.complete(run, req=req, identity=identity, evaluation=evaluation, latency_ms=latency_ms)
        await self._record_attempts(record, run, attempts)
        return ExecutionResult(run, req.kind, evaluation, identity, reservation is not None, latency_ms)
