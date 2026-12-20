"""Can a reviewed Speaking submission enter a dataset? READ-ONLY, derived from the existing Training Data rules every time it is asked; nothing is stored, decided or opened here.

The review state (Teacher, Admin) and dataset eligibility are two separate facts. A single-Teacher review approved by the Admin does NOT make a recording eligible. The path to a dataset is the
existing one: the Student's own AI-training consent -> training sample -> two independent Teacher reviews (or adjudication) -> Admin approval of the sample -> ingestion checks.
"""
from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.training_data import TrainingSample
from app.services.training_data import ingestion_service as ingestion
from app.services.training_data import labeling_eligibility
from app.services.training_data import service as training

# checks that belong to a chosen dataset version, not to the recording (they are verified again when a sample is added to a version)
_VERSION_CHECKS = {"no_duplicate", "version_open", "not_excluded"}
_SAMPLE = "select id from training_samples where source_type::text = 'student' and task_type::text = 'speaking_scoring' and source_record_id = :i"


async def _blocking_checks(db: AsyncSession, sample_id: uuid.UUID) -> list[str]:
    failed = [c for c in (await ingestion.evaluate(db, sample_id=sample_id, version_id=None))["failed"] if c not in _VERSION_CHECKS]
    if await training._exclusion_reason(db, await db.get(TrainingSample, sample_id)) is not None:  # noqa: SLF001
        failed.append("not_excluded")
    return failed


async def dataset_status(db: AsyncSession, submission_id: uuid.UUID) -> dict:
    """{"state": eligible | blocked, "sampleId", "reasons": [{"code", "source"}], "versions": n}. `source` says which rule set the code belongs to: "candidate" (why there is no training sample
    yet) or "ingestion" (what the existing sample still lacks)."""
    sample_id = await db.scalar(text(_SAMPLE), {"i": submission_id})
    if sample_id is None:
        r = await labeling_eligibility.evaluate(db, submission_id)
        return {"state": "blocked", "sampleId": None, "reasons": [{"code": "NO_TRAINING_SAMPLE", "source": "candidate"}] + [{"code": x["code"], "source": "candidate"} for x in r["reasons"]], "versions": 0}
    failed = await _blocking_checks(db, sample_id)
    versions = await db.scalar(text("select count(*) from training_dataset_members where sample_id = :s"), {"s": sample_id})
    return {"state": "blocked" if failed else "eligible", "sampleId": str(sample_id), "reasons": [{"code": c, "source": "ingestion"} for c in failed], "versions": versions}


async def training_jobs_using(db: AsyncSession, submission_id: uuid.UUID) -> int:
    """Training jobs that really started on a dataset holding this recording's transcript. The AI-training datasets keep no submission id, so the exact text is compared."""
    return await db.scalar(text("select count(distinct j.id) from ai_training_jobs j join ai_dataset_items i on i.version_id = j.dataset_version_id "
                                "join speaking_submissions s on s.id = :i and s.transcript_text = i.transcript where j.started_at is not null"), {"i": submission_id})


async def eligible_submissions(db: AsyncSession) -> set[uuid.UUID]:
    """Only an APPROVED training sample can pass, so only those are evaluated."""
    rows = (await db.execute(text("select t.id, t.source_record_id from training_samples t join speaking_reviews r on r.submission_id = t.source_record_id "
                                  "where t.source_type::text = 'student' and t.task_type::text = 'speaking_scoring' and t.status::text = 'approved'"))).all()
    return {r.source_record_id for r in rows if not await _blocking_checks(db, r.id)}
