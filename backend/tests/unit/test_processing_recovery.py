"""F-4 / F-1 / F-2 unit tests that need no database: configuration floors and defaults, scheduler registration, the pipeline's race guard and the lease contract."""
import asyncio
import inspect
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import Settings
from app.models.enums import SpeakingSubmissionStatus
from app.models.speaking import SpeakingSubmission
from app.services.speaking import pipeline, processing_lease, recovery


def test_every_recovery_flag_is_off_by_default_and_the_timeout_is_the_owner_decision() -> None:
    s = Settings()
    assert s.speaking_processing_reaper_enabled is False and s.speaking_run_reaper_enabled is False and s.training_reconciliation_enabled is False
    assert s.speaking_processing_timeout_seconds == 900 and recovery.STUCK_PROCESSING_FLOOR_SECONDS == 900
    assert s.training_auto_submission_enabled is False


def test_the_lease_outlives_arq_default_job_timeout_so_a_missing_lease_means_the_job_is_over() -> None:
    from arq.worker import Worker

    default = inspect.signature(Worker.__init__).parameters["job_timeout"].default
    assert default == processing_lease.ARQ_DEFAULT_JOB_TIMEOUT_SECONDS == 300
    assert processing_lease.LEASE_TTL_SECONDS > default
    assert processing_lease.LEASE_TTL_SECONDS < recovery.STUCK_PROCESSING_FLOOR_SECONDS        # so the lease has expired long before the 15-minute decision


def test_the_worker_cron_list_is_unchanged_while_every_recovery_flag_is_off_and_gains_the_sweep_only_when_one_is_on(monkeypatch) -> None:
    from app.core import config
    from app.workers import worker

    s = config.get_settings()
    for f in ("speaking_processing_reaper_enabled", "speaking_run_reaper_enabled", "training_reconciliation_enabled"):
        monkeypatch.setattr(s, f, False)
    assert [j.coroutine.__name__ for j in worker.build_cron_jobs()] == ["training_audio_retention_task", "speaking_review_sweep_task"]
    monkeypatch.setattr(s, "speaking_processing_reaper_enabled", True)
    assert [j.coroutine.__name__ for j in worker.build_cron_jobs()] == ["training_audio_retention_task", "speaking_review_sweep_task", "recovery_sweep_task"]


def test_a_real_run_refuses_while_its_flag_is_off_and_the_floor_cannot_be_lowered(monkeypatch) -> None:
    from app.core import config

    monkeypatch.setattr(config.get_settings(), "speaking_processing_reaper_enabled", False)
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(all=lambda: []))
    db.rollback = AsyncMock()
    with pytest.raises(recovery.RecoveryDisabled):
        asyncio.run(recovery.reap_stuck_processing_submissions(db, dry_run=False))
    out = asyncio.run(recovery.reap_stuck_processing_submissions(db, timeout_seconds=1, dry_run=True))
    assert out["timeout_seconds"] == 900 and out["candidates"] == 0


def test_the_reaper_fails_closed_when_the_worker_lease_cannot_be_read() -> None:
    class Row(tuple):
        pass

    sid = uuid.uuid4()
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(all=lambda: [(sid, uuid.uuid4(), datetime.now(UTC))]))
    db.rollback = AsyncMock()
    db.commit = AsyncMock()

    async def broken(_):
        raise ConnectionError("redis down")

    out = asyncio.run(recovery.reap_stuck_processing_submissions(db, dry_run=True, lease_checker=broken))
    assert out["skipped"] == "lease_unreadable" and out["candidates"] == 0
    db.commit.assert_not_called()


@pytest.mark.real_pipeline_guards
def test_the_pipeline_guard_reports_whether_the_row_is_still_processing() -> None:
    for status, expected in ((SpeakingSubmissionStatus.PROCESSING, True), (SpeakingSubmissionStatus.FAILED, False), (SpeakingSubmissionStatus.COMPLETED, False)):
        db = MagicMock()
        db.scalar = AsyncMock(return_value=status)
        assert asyncio.run(pipeline._still_processing(db, uuid.uuid4())) is expected


@pytest.mark.real_pipeline_guards
def test_a_late_worker_never_turns_a_recovered_submission_into_completed() -> None:
    """Simulates the race at unit level: the reaper already set FAILED; the (old) worker reaches its final write and must discard its result."""
    sub = SpeakingSubmission(id=uuid.uuid4(), user_id=uuid.uuid4(), lesson_id=None, topic="t", audio_file_path="p", status=SpeakingSubmissionStatus.PROCESSING, submitted_at=datetime.now(UTC))
    db = MagicMock()
    db.get = AsyncMock(return_value=sub)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.scalar = AsyncMock(return_value=SpeakingSubmissionStatus.FAILED)         # what SELECT ... FOR UPDATE sees
    from app.services.speaking.speaking_evaluation_service import SpeakingEvaluation
    from app.services.speaking.vosk_transcription_service import TranscriptResult, TranscriptWord

    transcript = TranscriptResult(text="hello world today", words=[TranscriptWord(word="hello", start=0.0, end=0.5, confidence=0.9)])
    items = [{"category": c, "score": v, "max_score": m, "feedback": "ok"} for c, v, m in (("content", 30, 40), ("grammar", 20, 25), ("vocabulary", 15, 20), ("fluency", 10, 15))]
    ev = SpeakingEvaluation.model_validate({"overall_score": 75.0, "max_score": 100, "rubric_breakdown": items, "overall_feedback": "ok", "grammar_notes": [], "vocabulary_notes": [], "fluency_notes": [], "corrected_version": "x", "strengths": [], "suggestions": []})
    with patch("app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw"), patch("app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav")), \
         patch("app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)), patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0), \
         patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=transcript)), patch("app.services.speaking.pipeline.evaluate_speaking", AsyncMock(return_value=ev)), \
         patch("app.services.speaking.pipeline.touch_lease", AsyncMock()), patch("app.services.speaking.pipeline.get_ollama_chat_provider", MagicMock()), \
         patch("app.services.speaking.pipeline.check_and_increment_ai_quota", AsyncMock(return_value="k")), patch("app.services.speaking.pipeline.refund_ai_quota", AsyncMock()):
        asyncio.run(pipeline.process_speaking_submission(db, submission_id=sub.id))
    assert sub.evaluation is None and sub.status != SpeakingSubmissionStatus.COMPLETED, "the stale worker must not publish its result"
    db.rollback.assert_awaited()


def test_a_duplicate_job_for_a_FAILED_legacy_submission_is_ignored_and_never_charges_quota() -> None:
    sub = SpeakingSubmission(id=uuid.uuid4(), user_id=uuid.uuid4(), lesson_id=None, topic="t", audio_file_path="p", status=SpeakingSubmissionStatus.FAILED, submitted_at=datetime.now(UTC), processing_error="x")
    db = MagicMock()
    db.get = AsyncMock(return_value=sub)
    db.commit = AsyncMock()
    quota = AsyncMock(return_value="k")
    with patch("app.services.speaking.pipeline.check_and_increment_ai_quota", quota), patch("app.services.speaking.pipeline.storage_service.read_bytes") as read:
        asyncio.run(pipeline.process_speaking_submission(db, submission_id=sub.id))
    quota.assert_not_called()
    read.assert_not_called()
    assert sub.status == SpeakingSubmissionStatus.FAILED and sub.processing_error == "x"
