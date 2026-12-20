"""Application layer for model-selectable Speaking scoring (production program, Phases 2-5). Everything here is flag-gated by `core.ai_scoring_flags` (all OFF).

  * `list_options` / `resolve_for_submit` - server-side model list and early rejection of ineligible options (the client sends only an option id);
  * `build_execution_service` - wires the pure execution service to the real ports (registry loader, provider factory, Redis quota, run store);
  * `rescore_submission` - Teacher re-score: authorise (course ownership + enrolment, or an active student share for free-topic audio), claim an idempotency
    key, run through the shared execution path, and return the result. It never touches the submission row, its evaluation, grades or progress;
  * share helpers - the Student-controlled, auditable sharing of free-topic audio with one named teacher.

The registry is only consulted when the task is in REGISTRY resolution mode; in SETTINGS mode (today's behaviour) selection is refused, never guessed.
Persistence (speaking_evaluation_runs new columns, speaking_submission_shares) is BLOCKED BY MIGRATION l3h8d0f2a4c6 / m4i9e1g3b5d7: with AI_RUN_PERSISTENCE_ENABLED off
every entry point refuses before touching anything.
"""

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ai_scoring_flags import AiScoringFlags, get_flags
from app.core.config import get_settings
from app.models.enums import AccountStatus, AiResolutionMode, AiTask, SpeakingSubmissionStatus, UserRole
from app.models.speaking import SpeakingSubmission
from app.models.user import User
from app.services.ai.model_registry.runtime import DigestProbe, load_task_resolution
from app.services.ai.model_selection import Audience, Option, OptionFacts, SelectionError, build_options, product_name_for_key, resolve_option
from app.services.ai.provider_factory import ProviderFactory
from app.services.speaking import scoring_input
from app.services.speaking.exact_scoring import camelize, scoring_version_of
from app.services.speaking.execution_adapters import RedisQuota, SqlRelationships, SqlRunStore
from app.services.speaking.quota_policy import decide_quota
from app.services.speaking.rescore_authorization import Actor, RescoreForbidden, SubmissionRef, authorize_rescore
from app.services.speaking.scoring_execution import ExecutionFailed, ExecutionRequest, RunConflict, RunKind, ScoringExecutionService
from app.services.speaking.scoring_finalizer import evaluation_payload, finalize_evaluation, profile_for
from app.services.speaking.scoring_input import ScoringInput
from app.services.speaking.speaking_evaluation_service import (
    PROMPT_PROFILE_V2,
    SYSTEM_PROMPT_TEMPLATE,
    SYSTEM_PROMPT_TEMPLATE_V2,
    SpeakingEvaluationModelOutput,
    evaluate_speaking,
)

TASK = AiTask.SPEAKING_SUBMISSION_EVAL
MAX_SHARE_DAYS = 30
_IDEM_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
# every other denial is reported as 404 so that submission ids cannot be probed
_FORBIDDEN_CODES = {"inactive", "role", "not_activated", "own_submission"}


def _http(code: int, error: str, message: str) -> HTTPException:
    return HTTPException(status_code=code, detail={"code": error, "message": message})


def selection_http(exc: SelectionError) -> HTTPException:
    code = {"unknown_model": 422, "digest_unavailable": 503, "no_default_model": 503, "ambiguous_default": 503}.get(exc.code, 409)
    return _http(code, exc.code, exc.message)


def audience_for(user: User) -> Audience:
    return Audience.STUDENT if user.role == UserRole.STUDENT else Audience.TEACHER


def prompt_identity() -> dict[str, str]:
    """Hashes derived from the code that actually runs (never from the client or the registry): the frozen prompt template and the structured-output schema."""
    prompt_hash = hashlib.sha256(SYSTEM_PROMPT_TEMPLATE.encode("utf-8")).hexdigest()
    schema_hash = hashlib.sha256(json.dumps(SpeakingEvaluationModelOutput.model_json_schema(), sort_keys=True).encode("utf-8")).hexdigest()
    contract = hashlib.sha256(f"speaking_eval_v1|{prompt_hash}|{schema_hash}".encode()).hexdigest()
    return {"profile": "speaking_eval_v1_template", "prompt_hash": prompt_hash, "schema_hash": schema_hash, "contract_hash": contract}


def prompt_identity_v2() -> dict[str, str]:
    """Same derivation for the `exact_match_v2` prompt profile (a separate prompt; the production identity above is unchanged and still pinned by the contract tests). The output schema is the same."""
    base = prompt_identity()
    prompt_hash = hashlib.sha256(SYSTEM_PROMPT_TEMPLATE_V2.encode("utf-8")).hexdigest()
    contract = hashlib.sha256(f"{PROMPT_PROFILE_V2}|{prompt_hash}|{base['schema_hash']}".encode()).hexdigest()
    return {"profile": PROMPT_PROFILE_V2, "prompt_hash": prompt_hash, "schema_hash": base["schema_hash"], "contract_hash": contract}


def _finalize_request(evaluation: Any, req: ExecutionRequest) -> Any:
    return finalize_evaluation(evaluation, reference_text=req.reference_text, transcript_text=req.transcript_text)


class RegistryOptions:
    """OptionsPort over the read-only loader (default digest cache 30 s; the worker uses a TTL-0 probe so a changed model is refused at execution time)."""

    def __init__(self, db: AsyncSession, *, probe: DigestProbe | None = None) -> None:
        self._db, self._probe = db, probe or DigestProbe()

    async def load(self) -> list[OptionFacts]:
        res = await load_task_resolution(self._db, TASK, digest_probe=self._probe)
        if res.resolution_mode != AiResolutionMode.REGISTRY:
            raise SelectionError("registry_mode_off", "Chọn mô hình chưa được bật cho tác vụ này.")
        return res.facts


def _require(ok: bool) -> None:
    if not ok:
        raise _http(status.HTTP_404_NOT_FOUND, "feature_disabled", "Tính năng chưa được bật.")


async def list_options(db: AsyncSession, user: User, *, flags: AiScoringFlags | None = None, options: Any = None) -> list[Option]:
    flags = flags or get_flags()
    _require(flags.can_select_model)
    try:
        return build_options(await (options or RegistryOptions(db)).load(), audience_for(user))
    except SelectionError as exc:
        raise selection_http(exc) from exc


async def resolve_for_submit(db: AsyncSession, user: User, option_id: str | None, *, flags: AiScoringFlags | None = None, options: Any = None) -> OptionFacts:
    """Early, server-side rejection (before any audio is stored). The worker resolves again with a fresh digest, so a model that changed meanwhile is refused there."""
    flags = flags or get_flags()
    _require(flags.can_select_model)
    try:
        return resolve_option(option_id, await (options or RegistryOptions(db)).load(), audience_for(user))
    except SelectionError as exc:
        raise selection_http(exc) from exc


def build_execution_service(db: AsyncSession, *, audience: Audience, fresh_digest: bool = False) -> ScoringExecutionService:
    s = get_settings()
    factory = ProviderFactory(base_url=s.ollama_chat_base_url, baseline_tag=s.ollama_chat_model)
    store = SqlRunStore(db, prompt_identity=prompt_identity(), new_run_id=uuid.uuid4, prompt_identity_v2=prompt_identity_v2())
    probe = DigestProbe(ttl=0.0, failure_ttl=0.0) if fresh_digest else None
    return ScoringExecutionService(options=RegistryOptions(db, probe=probe), factory=factory, quota=RedisQuota(), store=store, scorer=evaluate_speaking, finalize=_finalize_request)


def request_for(kind: RunKind, *, actor: User, owner_id: str, submission: SpeakingSubmission, option_id: str | None, reference_text: str | None = None,
                graded: ScoringInput | None = None) -> ExecutionRequest:
    """`reference_text` (from `scoring_finalizer.reference_text_for`) is set ONLY when exact_match_v2 applies; None keeps today's request exactly.
    `graded` = the answer without the capture verification words; by default it is rebuilt from what the stored evaluation recorded (re-score)."""
    graded = graded or scoring_input.for_stored(submission)
    q = decide_quota(kind, actor_id=str(actor.id), submission_owner_id=owner_id)
    return ExecutionRequest(
        kind=kind, audience=audience_for(actor), actor_id=str(actor.id), submission_id=str(submission.id), submission_owner_id=owner_id,
        topic=submission.topic, transcript_text=graded.text, low_confidence_words=graded.low_confidence_words, option_id=option_id,
        quota_user_id=q.quota_user_id, refund_on_failure=q.refund_on_failure,
        reference_text=reference_text, scoring_profile=profile_for(reference_text),
    )


# ---------------------------------------------------------------- re-score
class IdempotencyPort(Protocol):
    async def claim(self, key: str) -> bool: ...
    async def release(self, key: str) -> None: ...


class RedisIdempotency:
    TTL_SECONDS = 24 * 3600

    async def claim(self, key: str) -> bool:
        from app.core.rate_limit import get_redis

        return bool(await get_redis().set(f"rescore_idem:{key}", "1", nx=True, ex=self.TTL_SECONDS))

    async def release(self, key: str) -> None:
        from app.core.rate_limit import get_redis

        try:
            await get_redis().delete(f"rescore_idem:{key}")
        except Exception:  # noqa: BLE001 - the key expires anyway
            pass


@dataclass(frozen=True)
class RescoreOutcome:
    run_id: str
    correlation_id: str
    kind: str
    option_id: str
    version_label: str
    artifact_digest: str
    evaluation: dict
    quota_charged: bool
    latency_ms: int
    authorized_by: str


def actor_of(user: User) -> Actor:
    return Actor(str(user.id), str(user.role.value), bool(user.is_active), user.account_status == AccountStatus.ACTIVE)


async def rescore_submission(
    db: AsyncSession,
    *,
    actor: User,
    submission_id: uuid.UUID,
    option_id: str | None,
    idempotency_key: str,
    flags: AiScoringFlags | None = None,
    execution: ScoringExecutionService | None = None,
    idem: IdempotencyPort | None = None,
    relationships: Any = None,
) -> RescoreOutcome:
    flags = flags or get_flags()
    _require(flags.can_teacher_rescore)
    if not _IDEM_RE.match(idempotency_key or ""):
        raise _http(status.HTTP_422_UNPROCESSABLE_ENTITY, "bad_idempotency_key", "Idempotency-Key phải gồm 8-64 ký tự chữ, số, '-' hoặc '_'.")
    sub = await db.get(SpeakingSubmission, submission_id)
    if sub is None:
        raise _http(status.HTTP_404_NOT_FOUND, "not_found", "Không tìm thấy bài nộp.")
    ref = SubmissionRef(str(sub.id), str(sub.user_id), str(sub.lesson_id) if sub.lesson_id else None)
    try:
        reason = await authorize_rescore(actor_of(actor), ref, relationships or SqlRelationships(db), allow_free_topic_sharing=flags.can_share_free_topic)
    except RescoreForbidden as exc:
        if exc.code in _FORBIDDEN_CODES:
            raise _http(status.HTTP_403_FORBIDDEN, exc.code, exc.message) from exc
        raise _http(status.HTTP_404_NOT_FOUND, "not_found", "Không tìm thấy bài nộp.") from exc
    if sub.status != SpeakingSubmissionStatus.COMPLETED or not (sub.transcript_text or "").strip():
        raise _http(status.HTTP_409_CONFLICT, "original_not_ready", "Bài nộp chưa có bản ghi để chấm lại.")

    idem = idem or RedisIdempotency()
    key = f"{actor.id}:{sub.id}:{idempotency_key}"
    if not await idem.claim(key):
        raise _http(status.HTTP_409_CONFLICT, "duplicate_request", "Yêu cầu chấm lại này đã được gửi.")
    try:
        svc = execution or build_execution_service(db, audience=Audience.TEACHER, fresh_digest=True)
        from app.services.speaking.scoring_finalizer import reference_text_for

        reference_text = await reference_text_for(db, sub)   # None unless exact_match_v2 applies
        result = await svc.execute(request_for(RunKind.TEACHER_RESCORE, actor=actor, owner_id=str(sub.user_id), submission=sub, option_id=option_id, reference_text=reference_text))
    except SelectionError as exc:
        await idem.release(key)
        raise selection_http(exc) from exc
    except RunConflict as exc:
        await idem.release(key)
        raise _http(status.HTTP_409_CONFLICT, exc.code, "Một lượt chấm lại cho bài này đang được xử lý. Vui lòng đợi kết quả.") from exc
    except ExecutionFailed as exc:
        await idem.release(key)
        msg = "Chấm điểm không thành công. Lượt dùng đã được hoàn lại." if exc.quota_refunded else "Chấm điểm không thành công."
        raise _http(status.HTTP_502_BAD_GATEWAY, "scoring_failed", msg) from exc
    except BaseException:
        await idem.release(key)   # includes the limiter's HTTP 429 and any storage failure: nothing was scored, the caller may retry
        raise
    ident = result.identity
    return RescoreOutcome(
        result.run.run_id, result.run.correlation_id, result.kind.value, ident.option_id, ident.version_label, ident.artifact_digest,
        evaluation_payload(result.evaluation), result.quota_charged, result.latency_ms, reason,
    )


# ---------------------------------------------------------------- student-controlled shares (needs migration m4i9e1g3b5d7)
async def create_share(
    db: AsyncSession, *, student: User, submission_id: uuid.UUID, teacher_id: uuid.UUID, days: int, flags: AiScoringFlags | None = None
) -> dict:
    flags = flags or get_flags()
    _require(flags.can_share_free_topic)
    if student.role != UserRole.STUDENT or not 1 <= days <= MAX_SHARE_DAYS:
        raise _http(status.HTTP_422_UNPROCESSABLE_ENTITY, "bad_share", f"Thời hạn chia sẻ phải từ 1 đến {MAX_SHARE_DAYS} ngày.")
    sub = await db.get(SpeakingSubmission, submission_id)
    if sub is None or sub.user_id != student.id:
        raise _http(status.HTTP_404_NOT_FOUND, "not_found", "Không tìm thấy bài nộp.")
    if sub.lesson_id is not None:
        raise _http(status.HTTP_409_CONFLICT, "course_bound", "Bài nộp thuộc khóa học nên không chia sẻ theo cách này.")
    ok = (
        await db.execute(
            text(
                "select 1 from enrollments e join courses c on c.id = e.course_id join users u on u.id = c.teacher_id "
                "where e.user_id = :s and c.teacher_id = :t and u.is_active limit 1"
            ),
            {"s": student.id, "t": teacher_id},
        )
    ).first()
    if ok is None:
        raise _http(status.HTTP_404_NOT_FOUND, "teacher_not_found", "Không tìm thấy giáo viên phù hợp.")
    share_id = uuid.uuid4()
    expires = datetime.now(UTC) + timedelta(days=days)
    try:
        await db.execute(
            text("insert into speaking_submission_shares (id, submission_id, student_id, teacher_id, expires_at) values (:i, :s, :st, :t, :e)"),
            {"i": share_id, "s": sub.id, "st": student.id, "t": teacher_id, "e": expires},
        )
        await db.commit()
    except Exception as exc:  # noqa: BLE001 - duplicate open share or guard refusal
        await db.rollback()
        raise _http(status.HTTP_409_CONFLICT, "share_exists", "Bài này đã được chia sẻ với giáo viên đó.") from exc
    return {"shareId": str(share_id), "submissionId": str(sub.id), "teacherId": str(teacher_id), "expiresAt": expires.isoformat()}


async def revoke_share(db: AsyncSession, *, student: User, share_id: uuid.UUID, flags: AiScoringFlags | None = None) -> None:
    flags = flags or get_flags()
    _require(flags.can_share_free_topic)
    res = await db.execute(
        text("update speaking_submission_shares set revoked_at = now() where id = :i and student_id = :s and revoked_at is null"),
        {"i": share_id, "s": student.id},
    )
    await db.commit()
    if res.rowcount == 0:
        raise _http(status.HTTP_404_NOT_FOUND, "not_found", "Không tìm thấy chia sẻ đang hiệu lực.")


# ---------------------------------------------------------------- read models (SELECT only)
def _iso(v: Any) -> str | None:
    return v.isoformat() if v is not None else None


async def list_rescores(db: AsyncSession, *, actor: User, submission_id: uuid.UUID, flags: AiScoringFlags | None = None, relationships: Any = None) -> list[dict]:
    """Re-score history of ONE submission for the initiating teacher (an admin sees all). The same authorisation as a new re-score applies; the student owner does not see it."""
    flags = flags or get_flags()
    _require(flags.can_teacher_rescore)
    sub = await db.get(SpeakingSubmission, submission_id)
    if sub is None:
        raise _http(status.HTTP_404_NOT_FOUND, "not_found", "Không tìm thấy bài nộp.")
    ref = SubmissionRef(str(sub.id), str(sub.user_id), str(sub.lesson_id) if sub.lesson_id else None)
    try:
        await authorize_rescore(actor_of(actor), ref, relationships or SqlRelationships(db), allow_free_topic_sharing=flags.can_share_free_topic)
    except RescoreForbidden as exc:
        raise _http(status.HTTP_404_NOT_FOUND, "not_found", "Không tìm thấy bài nộp.") from exc
    rows = (await db.execute(
        text("select id, correlation_id, status, model_option_id, actual_model_ref, actual_model_digest, evaluation, quota_charged, quota_refunded, created_at, completed_at, latency_ms, user_id "
             "from speaking_evaluation_runs where submission_id = :s and run_kind = 'teacher_rescore' and (:admin or user_id = :u) order by created_at desc limit 100"),
        {"s": sub.id, "admin": actor.role == UserRole.ADMIN, "u": actor.id})).all()
    return [{"runId": str(r.id), "correlationId": str(r.correlation_id), "status": r.status, "optionId": r.model_option_id, "modelRef": r.actual_model_ref,
             "modelDigest": r.actual_model_digest, "evaluation": r.evaluation, "quotaCharged": r.quota_charged, "quotaRefunded": r.quota_refunded,
             "createdAt": _iso(r.created_at), "completedAt": _iso(r.completed_at), "latencyMs": r.latency_ms} for r in rows]


async def get_evaluation_model(db: AsyncSession, user: User, submission_id: uuid.UUID, *, flags: AiScoringFlags | None = None) -> dict | None:
    """M-G4. Visible to the owner of the submission (and an Admin). Reads the persisted run: which model, version and digest REALLY scored it.
    Only runs written by the model-selected path exist (`original` / `teacher_self`); a legacy submission answers None. 404 for anyone else (no existence leak)."""
    flags = flags or get_flags()
    _require(flags.can_select_model)
    sub = await db.get(SpeakingSubmission, submission_id)
    if sub is None or (sub.user_id != user.id and user.role != UserRole.ADMIN):
        raise _http(status.HTTP_404_NOT_FOUND, "not_found", "Không tìm thấy bài nộp.")
    row = (await db.execute(
        text("select r.run_kind, r.actual_model_ref, r.actual_model_digest, r.completed_at, v.version_label, m.key as model_key, m.display_name "
             "from speaking_evaluation_runs r left join ai_model_versions v on v.id = r.actual_model_version_id left join ai_models m on m.id = v.model_id "
             "where r.submission_id = :s and r.status = 'completed' and r.run_kind in ('original', 'teacher_self') order by r.completed_at desc nulls last limit 1"),
        {"s": sub.id})).first()
    if row is None:
        return None
    name = product_name_for_key(row.model_key or "", row.display_name or row.actual_model_ref or "")
    return {"run_kind": row.run_kind, "label": f"{name} ({row.version_label})" if row.version_label else name, "model_ref": row.actual_model_ref,
            "version_label": row.version_label, "digest_short": (row.actual_model_digest or "")[:12] or None, "completed_at": _iso(row.completed_at)}


async def list_my_shares(db: AsyncSession, *, student: User, flags: AiScoringFlags | None = None) -> list[dict]:
    flags = flags or get_flags()
    _require(flags.can_share_free_topic)
    rows = (await db.execute(
        text("select id, submission_id, teacher_id, created_at, expires_at, revoked_at from speaking_submission_shares where student_id = :s order by created_at desc limit 200"),
        {"s": student.id})).all()
    now = datetime.now(UTC)
    return [{"shareId": str(r.id), "submissionId": str(r.submission_id), "teacherId": str(r.teacher_id), "createdAt": _iso(r.created_at), "expiresAt": _iso(r.expires_at),
             "revokedAt": _iso(r.revoked_at), "state": "revoked" if r.revoked_at else "expired" if r.expires_at <= now else "active"} for r in rows]


async def list_share_teachers(db: AsyncSession, *, student: User, flags: AiScoringFlags | None = None) -> list[dict]:
    """The only teachers a student can pick: active teachers of courses the student is enrolled in."""
    flags = flags or get_flags()
    _require(flags.can_share_free_topic)
    rows = (await db.execute(
        text("select distinct u.id, u.full_name from enrollments e join courses c on c.id = e.course_id join users u on u.id = c.teacher_id where e.user_id = :s and u.is_active order by u.full_name"),
        {"s": student.id})).all()
    return [{"teacherId": str(r.id), "fullName": r.full_name} for r in rows]


async def list_shared_with_teacher(db: AsyncSession, *, teacher: User, flags: AiScoringFlags | None = None) -> list[dict]:
    """Active shares addressed to this teacher: submission id and topic only (no audio path, no transcript)."""
    flags = flags or get_flags()
    _require(flags.can_share_free_topic)
    rows = (await db.execute(
        text("select s.id as share_id, s.submission_id, s.expires_at, sub.topic, sub.submitted_at from speaking_submission_shares s join speaking_submissions sub on sub.id = s.submission_id "
             "where s.teacher_id = :t and s.revoked_at is null and s.expires_at > now() "
             "and exists (select 1 from enrollments e join courses c on c.id = e.course_id where e.user_id = s.student_id and c.teacher_id = s.teacher_id) "
             "order by s.created_at desc limit 200"), {"t": teacher.id})).all()
    return [{"shareId": str(r.share_id), "submissionId": str(r.submission_id), "topic": r.topic, "submittedAt": _iso(r.submitted_at), "expiresAt": _iso(r.expires_at)} for r in rows]


# O-12: what a STUDENT may see of Teacher re-scores of their OWN submission - results only, labelled as a teacher-initiated re-score.
STUDENT_RESCORE_LABEL = "Chấm lại bằng AI do giáo viên thực hiện"


def student_view_of_run(row: Any) -> dict:
    """Whitelist projection. No teacher id, run/correlation id, digest, quota, error text or model path ever reaches the student."""
    ev = row.evaluation or {}
    return {
        "kind": "teacher_rescore",
        "label": STUDENT_RESCORE_LABEL,
        "isOfficialGrade": False,
        "completedAt": _iso(row.completed_at),
        "overallScore": ev.get("overall_score"),
        "maxScore": ev.get("max_score"),
        "rubricBreakdown": ev.get("rubric_breakdown"),
        "overallFeedback": ev.get("overall_feedback"),
        "suggestions": ev.get("suggestions"),
        "scoringVersion": scoring_version_of(ev),
        "scoring": camelize(ev["scoring"]) if ev.get("scoring") else None,   # exact_match_v2 breakdown (word accuracy + four criteria), absent for legacy
    }


async def list_rescores_for_student(db: AsyncSession, *, student: User, submission_id: uuid.UUID, flags: AiScoringFlags | None = None) -> list[dict]:
    flags = flags or get_flags()
    _require(flags.can_teacher_rescore)
    sub = await db.get(SpeakingSubmission, submission_id)
    if student.role != UserRole.STUDENT or sub is None or sub.user_id != student.id:
        raise _http(status.HTTP_404_NOT_FOUND, "not_found", "Không tìm thấy bài nộp.")
    rows = (await db.execute(
        text("select completed_at, evaluation from speaking_evaluation_runs where submission_id = :s and run_kind = 'teacher_rescore' and status = 'completed' "
             "and evaluation is not null order by completed_at desc limit 50"), {"s": sub.id})).all()
    return [student_view_of_run(r) for r in rows]
