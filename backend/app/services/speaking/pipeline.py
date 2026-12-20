"""Speaking submission pipeline orchestrator — audio normalize -> Vosk
transcribe -> Ollama evaluate -> persist. Mirrors
services/ai/ingestion_service.py's role for slide processing: same
try/except-to-FAILED shape, same "catch everything, never raise, never
crash the worker" discipline for every *ordinary* failure, so arq's
default retry policy is never triggered by one — the task returns
normally, with the row already marked FAILED. The one deliberate
exception is `asyncio.CancelledError` (see its own except-branch below):
a real cancellation (arq's job_timeout, or a worker shutdown) is still
allowed to propagate, after best-effort marking the row FAILED first —
never swallowed, since silently absorbing a cancellation would leave an
unresponsive worker slot, which is worse than the stuck-row problem this
specifically guards against."""

import asyncio
import logging
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.ai_scoring_flags import get_flags
from app.core.rate_limit import check_and_increment_ai_quota, refund_ai_quota
from app.models.enums import SpeakingSubmissionStatus
from app.models.speaking import SpeakingSubmission
from app.models.speaking_content import SpeakingReferenceSentence
from app.models.user import User
from app.schemas.speaking import TranscriptWordOut
from app.services.ai.ollama_chat_provider import get_ollama_chat_provider
from app.services.speaking.audio_processing import (
    AudioProcessingError,
    SilentAudioError,
    normalize_to_wav,
    validate_normalized_audio,
    wav_duration_seconds,
)
from app.services.speaking.pronunciation.service import score_pronunciation
from app.services.speaking.processing_lease import touch_lease
from app.services.ai import gpu_guard
from app.services.ai.model_warmup import ensure_model_ready
from app.services.speaking import scoring_input
from app.services.speaking.pronunciation_result_store import save_pronunciation_result
from app.services.speaking.scoring_finalizer import evaluation_payload as _evaluation_payload
from app.services.speaking.scoring_finalizer import finalize_evaluation, profile_for, reference_text_for
from app.services.speaking.scoring_plausibility import ImplausibleEvaluation, require_plausible
from app.services.speaking.speaking_evaluation_service import SpeakingEvaluation, evaluate_speaking
from app.services.speaking.user_errors import UserFacingError, ai_paused_message, user_safe_processing_error
from app.services.speaking.vosk_transcription_service import (
    VoskTranscriptionError,
    transcribe,
)
from app.services.storage_service import storage_service

logger = logging.getLogger("tlearn.speaking_pipeline")


class _QuotaCharge:
    """The ONE daily-quota unit charged by this execution of the legacy path (Master 4.1.1, fix C). `refund()` gives it back at most once, whoever calls it - the plausibility branch, the
    failure handler, the cancellation handler, a duplicate or a concurrent caller: the flag is set BEFORE the awaited Redis call, so a second caller never reaches Redis. Only failures that are
    not the student's fault reach it (every exception after the charge is a system-side failure: provider, parsing, internal); nothing is refunded when nothing was charged
    (validation, silence, a too-short transcript and an over-limit 429 all happen before the charge)."""

    def __init__(self) -> None:
        self._reservation: str | None = None
        self._refund_started = False

    def hold(self, reservation: str) -> None:
        self._reservation = reservation

    async def refund(self) -> bool:
        if self._reservation is None or self._refund_started:
            return False
        self._refund_started = True
        return await refund_ai_quota(self._reservation)

# LOCAL-RAG-11C-2: no existing product/codebase precedent was found for a
# minimum-content threshold on a Speaking transcript (Assignment's
# `word_count_min` is writing-only, per-assignment, and Speaking is
# deliberately not linked to Assignment — see models/speaking.py's own
# docstring). This value is a PROVISIONAL, conservative floor meant only to
# catch degenerate transcripts (empty, or a single stray word from
# background noise) before spending an AI call on them -- it is NOT a
# product-approved "minimum effort" bar and should be reviewed/confirmed
# separately before being relied on as such.
MIN_TRANSCRIPT_WORD_COUNT = 3


async def _still_processing(db: AsyncSession, submission_id: uuid.UUID) -> bool:
    """F-4 race guard: lock the row and confirm nobody (the stuck-processing reaper) moved it out of PROCESSING while this worker was busy. A late, old worker must NEVER turn a recovered
    (FAILED) submission into COMPLETED, and the reaper's compare-and-set waits on this lock if the worker is committing right now, so exactly one of the two outcomes wins."""
    current = await db.scalar(select(SpeakingSubmission.status).where(SpeakingSubmission.id == submission_id).with_for_update())
    return current == SpeakingSubmissionStatus.PROCESSING


async def _record_rejected_legacy_run(db: AsyncSession, submission: SpeakingSubmission, *, code: str, refunded: bool) -> None:
    """Durable, immutable record of a legacy grade rejected as implausible and of what happened to the quota charge (one row per attempt, own
    correlation id). Needs the l3h8 columns, so it is written only where AI_RUN_PERSISTENCE_ENABLED is on (migration applied); elsewhere the refund
    decision is in the structured log line only. Best effort by design: a failure here must never replace the real failure."""
    logger.warning("legacy grade rejected submission=%s code=%s quota_refunded=%s", submission.id, code, refunded)
    if not get_flags().run_persistence:
        return
    try:
        owner = await db.get(User, submission.user_id)
        kind = {"student": "original", "teacher": "teacher_self"}.get(owner.role.value if owner is not None else "")
        if kind is None:
            return
        await db.execute(
            text("insert into speaking_evaluation_runs (id, submission_id, user_id, run_kind, correlation_id, status, error, quota_charged, quota_refunded, "
                 "prompt_profile, completed_at) values (cast(:id as uuid), cast(:s as uuid), cast(:u as uuid), :k, cast(:c as uuid), 'failed', :e, true, :r, 'legacy', now())"),
            {"id": str(uuid.uuid4()), "s": str(submission.id), "u": str(submission.user_id), "k": kind, "c": str(uuid.uuid4()),
             "e": f"implausible_evaluation:{code}"[:500], "r": bool(refunded)},
        )
        await db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("could not record the rejected legacy run for submission %s", submission.id)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass


async def process_speaking_submission(
    db: AsyncSession,
    *,
    submission_id: uuid.UUID,
    model_option_id: str | None = None,
    run_kind: str | None = None,
) -> None:
    submission = await db.get(SpeakingSubmission, submission_id)
    if submission is None:
        logger.warning("process_speaking_submission: submission %s not found", submission_id)
        return
    # A duplicate or retried job for a submission that is no longer PROCESSING must never run again: it would charge quota twice and, on the legacy
    # path, silently OVERWRITE a stored transcript / evaluation (history mutation). Final-acceptance audit finding F-3: this guard used to apply to the
    # model-selectable path only. Every enqueue site creates the row as PROCESSING and commits before enqueueing, so a legitimate first job always passes.
    if submission.status != SpeakingSubmissionStatus.PROCESSING:
        logger.warning("process_speaking_submission: submission %s is %s, job ignored", submission_id, submission.status)
        return
    selectable = model_option_id is not None or run_kind is not None
    await touch_lease(submission_id)          # F-4: tells the stuck-processing reaper that a worker took this job (best effort, expires on its own)

    # Kept in local variables, not just on `submission` — if Gemini fails
    # after Vosk already succeeded, the except block's db.rollback() expires
    # uncommitted attributes on the ORM object (a real SQLAlchemy AsyncSession
    # behavior, confirmed via real E2E), which would otherwise wipe out a
    # transcript that was already produced successfully.
    transcript_text: str | None = None
    transcript_words: list[dict] | None = None
    duration_seconds: float | None = None
    # LOCAL-PRONUNCIATION-PROTOTYPE: captured only once audio has already
    # passed validate_normalized_audio() below, so the experimental stage
    # at the end of this function never needs to re-decode or re-validate
    # audio, and never runs on audio that failed that check.
    wav_bytes_for_pronunciation: bytes | None = None
    charge = _QuotaCharge()

    try:
        original_bytes = storage_service.read_bytes(submission.audio_file_path)

        try:
            wav_bytes = await normalize_to_wav(original_bytes)
        except AudioProcessingError as exc:
            logger.warning("audio normalization failed for submission %s: %s", submission_id, exc)   # technical detail stays in the server log
            raise UserFacingError("Không thể xử lý file ghi âm. Vui lòng ghi âm lại và thử lại.") from exc

        # LOCAL-SPEAKUP-P0-FIX: audio-level check, before the Vosk decode —
        # catches empty/digitally-silent audio directly from the waveform,
        # independent of whatever a downstream ASR engine does or doesn't
        # recognize for it. Deliberately separate from the post-transcript
        # checks below (word_count etc.), which catch audio that has real
        # signal but Vosk still couldn't turn into usable text — the two
        # failure reasons are different and get different messages.
        try:
            validate_normalized_audio(wav_bytes)
        except SilentAudioError as exc:
            raise UserFacingError(f"Âm thanh im lặng hoặc không có nội dung: {exc}") from exc
        except AudioProcessingError as exc:
            logger.warning("audio validation failed for submission %s: %s", submission_id, exc)
            raise UserFacingError("File ghi âm không hợp lệ. Vui lòng ghi âm lại và thử lại.") from exc
        wav_bytes_for_pronunciation = wav_bytes

        try:
            transcript = await transcribe(wav_bytes)
        except VoskTranscriptionError as exc:
            logger.warning("speech-to-text failed for submission %s: %s", submission_id, exc)
            raise UserFacingError("Không thể nhận dạng giọng nói. Vui lòng thử lại.") from exc

        transcript_text = transcript.text
        transcript_words = [
            TranscriptWordOut(
                word=w.word, start=w.start, end=w.end, confidence=w.confidence
            ).model_dump(mode="json", by_alias=True)
            for w in transcript.words
        ]
        duration_seconds = wav_duration_seconds(wav_bytes)

        submission.transcript_text = transcript_text
        submission.transcript_words = transcript_words
        submission.duration_seconds = duration_seconds

        # Block before calling the AI grader: an empty or near-empty
        # transcript cannot be honestly scored against the content/grammar/
        # vocabulary/fluency rubric, and must never produce a fabricated
        # evaluation. The transcript itself (set on `submission` above) is
        # still kept -- only grading is skipped. Raising here reuses the
        # existing except-block below (FAILED + processing_error), same as
        # any other failure in this pipeline -- no separate error path.
        stripped_transcript = transcript_text.strip()
        if not stripped_transcript:
            raise UserFacingError("Không nhận dạng được nội dung nói trong file ghi âm.")
        word_count = len(stripped_transcript.split())
        if word_count < MIN_TRANSCRIPT_WORD_COUNT:
            raise UserFacingError(
                f"Nội dung ghi âm quá ngắn để chấm điểm (nhận dạng được {word_count} từ, "
                f"cần tối thiểu {MIN_TRANSCRIPT_WORD_COUNT} từ)."
            )
        # The grader reads the answer only: the verification words of a server-timed capture are left out of ITS input. The stored audio and transcript keep them.
        graded = await scoring_input.for_recording(db, user_id=submission.user_id, audio=original_bytes, wav=wav_bytes, transcript=transcript)
        word_count = len(graded.text.split())
        if word_count < MIN_TRANSCRIPT_WORD_COUNT:
            raise UserFacingError(
                f"Nội dung ghi âm quá ngắn để chấm điểm (ngoài các từ xác nhận chỉ nhận dạng được {word_count} từ, "
                f"cần tối thiểu {MIN_TRANSCRIPT_WORD_COUNT} từ)."
            )

        async with gpu_guard.scoring_slot():      # one scoring at a time, never started on a hot GPU
            # A cold model start (10-70 s, measured) is paid here, before and outside the 60 s scoring budget (worker only, best effort).
            await ensure_model_ready()

            # LOCAL-AI-11C-3: Speaking evaluation routed to the local Ollama chat
            # provider here, at this single call site — same pattern as Writing
            # grading's LOCAL-AI-05A migration (assignment_service.submit_writing).
            # No Gemini/OpenAI fallback: `evaluate_speaking()`'s `chat_provider`
            # is a required argument with no default at all (2026-10-28 provider
            # hardening) — omitting it would raise `TypeError`, not silently
            # reach Gemini.
            if selectable:
                # ONE shared execution path (registry-resolved model, quota, run record). Imported here so the legacy path never loads it.
                from app.services.ai.model_selection import Audience
                from app.services.speaking.ai_scoring_service import build_execution_service, request_for
                from app.services.speaking.scoring_execution import RunKind
                from app.models.user import User

                actor = await db.get(User, submission.user_id)
                kind = RunKind(run_kind or RunKind.ORIGINAL.value)
                if kind is RunKind.TEACHER_RESCORE:
                    raise RuntimeError("a re-score is never executed by the submission pipeline")
                expected_role = "student" if kind is RunKind.ORIGINAL else "teacher"
                if actor is None or actor.role.value != expected_role:
                    raise RuntimeError("the run kind does not match the role of the submission owner")
                submission.transcript_text = transcript.text   # request_for reads the transcript from the row
                submission.transcript_words = transcript_words
                audience = Audience.STUDENT if kind is RunKind.ORIGINAL else Audience.TEACHER
                from app.services.ai.model_selection import SelectionError
                from app.services.speaking.scoring_execution import ExecutionFailed, RunConflict

                reference_text = await reference_text_for(db, submission)   # None unless exact_match_v2 applies (flag on + a reference sentence)
                try:
                    result = await build_execution_service(db, audience=audience, fresh_digest=True).execute(
                        request_for(kind, actor=actor, owner_id=str(submission.user_id), submission=submission, option_id=model_option_id, reference_text=reference_text, graded=graded)
                    )
                except SelectionError as exc:      # fixed, user-safe message (e.g. the model is no longer eligible)
                    raise UserFacingError(exc.message) from exc
                except ExecutionFailed as exc:     # provider/internal detail stays in the server log and the run record, never in the student-visible error
                    logger.warning("scoring failed for submission %s run %s correlation %s", submission_id, exc.run_id, exc.correlation_id)
                    from app.services.speaking.user_errors import MALFORMED_AI_ERROR, is_malformed_ai_failure

                    if paused := ai_paused_message(exc):
                        raise UserFacingError(paused) from exc
                    raise UserFacingError(MALFORMED_AI_ERROR if is_malformed_ai_failure(exc) else "Chấm điểm bằng AI không thành công. Vui lòng thử lại sau.") from exc
                except RunConflict as exc:
                    raise UserFacingError("Bài nộp này đang được chấm. Vui lòng đợi kết quả.") from exc
                evaluation = result.evaluation
            else:
                # The daily AI quota is charged HERE (same moment and same 429 behaviour as before: evaluate_speaking used to charge first) so the
                # reservation is known and can be returned exactly once if the grade is rejected before it is stored (owner decision, Master 3).
                charge.hold(await check_and_increment_ai_quota(str(submission.user_id)))
                reference_text = await reference_text_for(db, submission)   # None unless exact_match_v2 applies (flag on + a reference sentence)
                evaluation = await evaluate_speaking(
                    topic=submission.topic,
                    transcript_text=graded.text,
                    low_confidence_words=graded.low_confidence_words,
                    user_id=str(submission.user_id),
                    chat_provider=get_ollama_chat_provider(),
                    charge_quota=False,
                    **({} if reference_text is None else {"prompt_profile": profile_for(reference_text), "reference_text": reference_text}),
                )
                # Schema-valid is not plausible: a grade on an invented small scale is never persisted (FAILED with a fixed, user-safe message).
                try:
                    plausibility = require_plausible(evaluation, graded.text, low_confidence_words=graded.low_confidence_words)
                    if plausibility.warnings:
                        logger.warning("plausibility warning for submission %s: %s (grade stored unchanged)", submission_id, ",".join(plausibility.warnings))
                except ImplausibleEvaluation as exc:
                    logger.warning("implausible evaluation rejected for submission %s: %s", submission_id, exc.code)
                    refunded = await charge.refund()
                    await _record_rejected_legacy_run(db, submission, code=exc.code, refunded=refunded)
                    raise UserFacingError("Kết quả chấm điểm không hợp lệ. Vui lòng nộp lại bài.") from exc
                if reference_text is not None:   # AFTER the plausibility guard (which judges the model's rubric exactly as returned): Exact Word Matching 50 + rubric 50, computed by the backend
                    evaluation = finalize_evaluation(evaluation, reference_text=reference_text, transcript_text=graded.text)
        evaluation_payload = _evaluation_payload(evaluation)
        # LOCAL-SPEAKUP-P0-FIX: re-validate the EXACT JSON about to be
        # persisted against SpeakingEvaluation's own schema (required
        # rubric categories, overall_score matching the rubric sum, etc. —
        # see speaking_evaluation_service.py's validators) before marking
        # this submission COMPLETED. `evaluation` is already a
        # SpeakingEvaluation instance at this point, so in the current
        # code this re-validation is a cheap, expected-to-always-pass
        # round trip -- its purpose is to make it structurally impossible
        # for a submission to ever reach COMPLETED with data that
        # wouldn't itself satisfy that schema, regardless of how such a
        # mismatch could arise (a future refactor of this call site, a
        # provider returning an unexpected shape, etc.), rather than
        # relying solely on evaluate_speaking()'s return type being
        # correct by convention. Any failure here is treated exactly like
        # any other pipeline failure below: FAILED + processing_error,
        # never a fabricated or partial COMPLETED result.
        SpeakingEvaluation.model_validate(evaluation_payload)
        if graded.excluded:
            evaluation_payload["scoring_input"] = graded.record()      # what the grader did not see (absent when it read the whole transcript)
        if not await _still_processing(db, submission.id):
            await db.rollback()
            logger.warning("process_speaking_submission: submission %s was recovered (no longer PROCESSING) while this worker was still running: result discarded, nothing overwritten", submission_id)
            return
        submission.evaluation = evaluation_payload

        submission.status = SpeakingSubmissionStatus.COMPLETED
        submission.processing_error = None
        await db.commit()
    except asyncio.CancelledError:
        # LOCAL-SPEAKUP-STABILIZATION: asyncio.CancelledError is a
        # BaseException (Python 3.8+), never caught by `except Exception`
        # below -- confirmed empirically (not just by reading the stdlib
        # docs: a real asyncio.wait_for()-triggered cancellation of this
        # function was observed to leave the row stuck in PROCESSING,
        # zero commits) that without this branch, a cancellation (arq's
        # own job_timeout=300s default, or a worker shutdown) leaves the
        # row stuck in PROCESSING forever -- nothing else ever revisits
        # it. Best-effort mark FAILED with the same transcript-preservation
        # behavior as every other failure path, then re-raise -- a
        # cancellation must still actually cancel the task; swallowing it
        # here would be worse (an unresponsive worker slot) than the
        # stuck-row bug this fixes.
        cancel_refunded = await charge.refund()   # a cancelled/timed-out job after the charge is a system-side failure: the unit goes back (at most once)
        if cancel_refunded:
            logger.warning("legacy quota refunded after cancellation for submission %s", submission_id)
        try:
            await db.rollback()
            submission.transcript_text = transcript_text
            submission.transcript_words = transcript_words
            submission.duration_seconds = duration_seconds
            submission.status = SpeakingSubmissionStatus.FAILED
            submission.processing_error = (
                "Quá trình xử lý bị hủy hoặc vượt quá thời gian cho phép."
            )
            await db.commit()
        except Exception:  # noqa: BLE001 — best-effort only; never mask the cancellation
            logger.exception(
                "process_speaking_submission: failed to persist FAILED state after "
                "cancellation for submission %s",
                submission_id,
            )
        logger.warning(
            "process_speaking_submission cancelled for submission %s", submission_id
        )
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced to the student via status polling
        refunded = await charge.refund()   # no-op when nothing was charged or when the plausibility branch already refunded this charge
        await db.rollback()
        # Reapply any transcript already produced before this failure — see
        # the comment above; rollback() expired it off `submission`, but the
        # local variables above were never part of the transaction.
        submission.transcript_text = transcript_text
        submission.transcript_words = transcript_words
        submission.duration_seconds = duration_seconds
        submission.status = SpeakingSubmissionStatus.FAILED
        submission.processing_error = user_safe_processing_error(exc)   # fix B: never the raw exception text (provider URLs, hosts, paths ...)
        await db.commit()
        logger.exception("process_speaking_submission failed for submission %s (quota_refunded_now=%s)", submission_id, refunded)   # the full detail stays here, server-side
        return

    # Final integration round: a scored STUDENT recording is handed to Teacher review automatically when (and only when) the backend verifies every consent / eligibility rule. Runs only
    # AFTER the result is committed, can never change it, and never raises (see training_data/auto_submission_service.py). OFF unless TRAINING_AUTO_SUBMISSION_ENABLED.
    if submission.status == SpeakingSubmissionStatus.COMPLETED and get_settings().training_auto_submission_enabled:
        from app.services.training_data.auto_submission_service import safe_submit

        await safe_submit(db, submission.id)

    # LOCAL-PRONUNCIATION-PROTOTYPE: experimental, feature-flagged, OFF by
    # default (settings.speech_pronunciation_enabled). Runs only AFTER the
    # main pipeline above has already committed a COMPLETED result, and is
    # wrapped in its own isolated try/except: any failure here must never
    # turn an already-successful submission into FAILED, and must never
    # touch `submission.status`/`submission.evaluation`. A genuine
    # cancellation during this stage is still allowed to propagate (same
    # discipline as the main pipeline's own CancelledError handling above)
    # -- it is not swallowed. Result is persisted to a JSON sidecar (see
    # pronunciation_result_store.py), never a database column -- no
    # migration was approved for this prototype.
    settings = get_settings()
    pronunciation_eligible = (
        settings.speech_pronunciation_enabled
        and submission.status == SpeakingSubmissionStatus.COMPLETED
    )
    if pronunciation_eligible:
        try:
            reference_text: str | None = None
            if submission.reference_sentence_id is not None:
                reference = await db.get(
                    SpeakingReferenceSentence, submission.reference_sentence_id
                )
                reference_text = reference.sentence_text if reference is not None else None

            if wav_bytes_for_pronunciation is None:
                pronunciation_result = {
                    "status": "insufficient_data",
                    "reason": "normalized_audio_unavailable",
                }
            else:
                pronunciation_result = score_pronunciation(
                    wav_bytes=wav_bytes_for_pronunciation,
                    reference_text=reference_text,
                    audio_passed_silence_check=True,
                )
            save_pronunciation_result(submission.id, pronunciation_result)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- must never affect the already-COMPLETED submission
            logger.exception(
                "process_speaking_submission: pronunciation scoring stage failed for "
                "submission %s (experimental, does not affect the main submission result)",
                submission_id,
            )
