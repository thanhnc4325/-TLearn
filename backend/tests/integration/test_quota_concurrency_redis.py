"""Shared 50/day Teacher quota under REAL concurrency, against a dedicated scratch Redis only (O-9). Skipped unless TLEARN_SCRATCH_REDIS_TEST=1.
Every test uses unique random user ids (no collisions, nothing of anyone's real counter) and deletes its own keys. Never point this at the real Redis."""
import asyncio
import os
import uuid

import pytest
from fastapi import HTTPException

from app.core import rate_limit
from app.core.config import get_settings
from app.services.ai.model_selection import Audience, OptionFacts
from app.models.enums import AiModelOrigin, AiModelStatus
from app.services.speaking.execution_adapters import RedisQuota
from app.services.speaking.quota_policy import decide_quota
from app.services.speaking.scoring_execution import ExecutionFailed, ExecutionRequest, RunHandle, RunKind, ScoringExecutionService

pytestmark = pytest.mark.skipif(os.environ.get("TLEARN_SCRATCH_REDIS_TEST") != "1", reason="scratch-Redis test")

DIG = "a" * 64
BASE = OptionFacts("speaking-8b", "Qwen3:8B", "ver", AiModelStatus.ACTIVE, AiModelOrigin.EXTERNAL_PULL, True, True, True, True, True, DIG, DIG, True,
                   model_key="qwen3-8b", version_label="v1", artifact_ref="qwen3:8b", config_sha256="1" * 64)
LIMIT = get_settings().max_ai_requests_per_day_per_user


@pytest.fixture(autouse=True)
async def redis_clean():
    rate_limit._redis = None            # the cached client is bound to the previous test's event loop
    client = rate_limit.get_redis()
    assert "scratch" in os.environ.get("REDIS_HOST", ""), "refusing to run: REDIS_HOST is not a scratch Redis"
    created: list[str] = []
    yield created
    for uid in created:
        await client.delete(rate_limit._quota_key(uid))
    await client.aclose()
    rate_limit._redis = None


class Options:
    async def load(self):
        return [BASE]


class Factory:
    def for_option(self, facts, audience):
        return object()


class Store:
    def __init__(self):
        self.created = self.failed = self.completed = 0

    async def create(self, req, chosen, cid, quota_charged):
        self.created += 1
        return RunHandle(f"r{self.created}", cid)

    async def complete(self, run, **kw):
        self.completed += 1

    async def fail(self, run, *, error, quota_refunded):
        self.failed += 1


def service(scorer, store=None):
    return ScoringExecutionService(options=Options(), factory=Factory(), quota=RedisQuota(), store=store or Store(), scorer=scorer)


def request(kind, teacher, owner):
    q = decide_quota(kind, actor_id=teacher, submission_owner_id=owner)
    return ExecutionRequest(kind, Audience.TEACHER, teacher, str(uuid.uuid4()), owner, "t", "words words words", [], "speaking-8b", q.quota_user_id, q.refund_on_failure)


async def ok(**kw):
    await asyncio.sleep(0)
    from tests.unit.test_scoring_execution import make_eval   # a real, plausible SpeakingEvaluation: the plausibility guard rejects dict stand-ins
    return make_eval()


async def used(uid):
    return int(await rate_limit.get_redis().get(rate_limit._quota_key(uid)) or 0)


async def test_two_hundred_concurrent_charges_admit_exactly_the_limit(redis_clean):
    uid = str(uuid.uuid4())
    redis_clean.append(uid)
    results = await asyncio.gather(*[rate_limit.check_and_increment_ai_quota(uid) for _ in range(200)], return_exceptions=True)
    ok_n = sum(isinstance(r, str) for r in results)
    denied = [r for r in results if isinstance(r, HTTPException)]
    assert ok_n == LIMIT and len(denied) == 200 - LIMIT and all(d.status_code == 429 for d in denied)


async def test_self_scoring_and_rescoring_share_one_teacher_counter_under_concurrency(redis_clean):
    teacher, student = str(uuid.uuid4()), str(uuid.uuid4())
    redis_clean.extend([teacher, student])
    svc = service(ok)
    reqs = [request(RunKind.TEACHER_SELF if i % 2 else RunKind.TEACHER_RESCORE, teacher, teacher if i % 2 else student) for i in range(120)]
    results = await asyncio.gather(*[svc.execute(r) for r in reqs], return_exceptions=True)
    succeeded = [r for r in results if not isinstance(r, BaseException)]
    assert len(succeeded) == LIMIT and all(isinstance(r, HTTPException) and r.status_code == 429 for r in results if isinstance(r, BaseException))
    assert await used(teacher) >= LIMIT and await used(student) == 0, "a re-score must never touch the student's counter"
    assert {r.kind for r in succeeded} == {RunKind.TEACHER_SELF, RunKind.TEACHER_RESCORE}


async def test_failures_refund_exactly_once_and_free_capacity_for_others(redis_clean):
    teacher, student = str(uuid.uuid4()), str(uuid.uuid4())
    redis_clean.extend([teacher, student])
    store = Store()

    async def boom(**kw):
        raise ValueError("model returned invalid JSON")
    svc_bad, svc_ok = service(boom, store), service(ok, store)
    bad = await asyncio.gather(*[svc_bad.execute(request(RunKind.TEACHER_RESCORE, teacher, student)) for _ in range(30)], return_exceptions=True)
    assert all(isinstance(b, ExecutionFailed) and b.quota_refunded for b in bad) and store.failed == 30
    assert await used(teacher) == 0, "30 charges and 30 single refunds"
    good = await asyncio.gather(*[svc_ok.execute(request(RunKind.TEACHER_SELF, teacher, teacher)) for _ in range(LIMIT)])
    assert len(good) == LIMIT and await used(teacher) == LIMIT, "the refunded capacity is fully reusable"


async def test_refund_is_floored_atomic_and_cannot_be_replayed_into_extra_capacity(redis_clean):
    uid = str(uuid.uuid4())
    redis_clean.append(uid)
    key = await rate_limit.check_and_increment_ai_quota(uid)
    outcomes = await asyncio.gather(*[rate_limit.refund_ai_quota(key) for _ in range(20)])
    assert await used(uid) == 0, "never below zero even if a refund is replayed"
    assert sum(outcomes) >= 1
    await asyncio.gather(*[rate_limit.check_and_increment_ai_quota(uid) for _ in range(LIMIT)])
    with pytest.raises(HTTPException):
        await rate_limit.check_and_increment_ai_quota(uid)


async def test_student_legacy_semantics_charge_without_refund_on_scoring_failure(redis_clean):
    student = str(uuid.uuid4())
    redis_clean.append(student)

    async def boom(**kw):
        raise ValueError("x")
    q = decide_quota(RunKind.ORIGINAL, actor_id=student, submission_owner_id=student)
    req = ExecutionRequest(RunKind.ORIGINAL, Audience.STUDENT, student, "s", student, "t", "w w w", [], "speaking-8b", q.quota_user_id, q.refund_on_failure)
    with pytest.raises(ExecutionFailed) as e:
        await service(boom).execute(req)
    assert e.value.quota_refunded is False and await used(student) == 1


async def test_plausibility_rejections_refund_each_reservation_exactly_once_under_real_concurrency(redis_clean):
    """Master 3 policy: a grade rejected as implausible before it is stored returns the unit once, for the Student legacy semantics too; valid grades keep theirs."""
    from tests.unit.test_scoring_execution import make_eval
    student = str(uuid.uuid4())
    redis_clean.append(student)
    LONGER = " ".join(["word"] * 40)

    async def mixed(**kw):
        await asyncio.sleep(0)
        return make_eval(3.5, 2.5, 3.5, 2.5) if kw["transcript_text"].startswith("bad") else make_eval()

    q = decide_quota(RunKind.ORIGINAL, actor_id=student, submission_owner_id=student)
    def req(text):
        return ExecutionRequest(RunKind.ORIGINAL, Audience.STUDENT, student, str(uuid.uuid4()), student, "t", text, [], "speaking-8b", q.quota_user_id, q.refund_on_failure)

    jobs = [service(mixed).execute(req("bad " + LONGER)) for _ in range(10)] + [service(mixed).execute(req("good " + LONGER)) for _ in range(5)]
    out = await asyncio.gather(*jobs, return_exceptions=True)
    failed = [o for o in out if isinstance(o, ExecutionFailed)]
    assert len(failed) == 10 and all(f.quota_refunded for f in failed)
    assert await used(student) == 5, "the 10 rejected requests were returned, the 5 stored grades stay charged"


async def test_legacy_pipeline_rejection_refunds_through_the_real_limiter(redis_clean):
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.core.ai_scoring_flags import AiScoringFlags
    from app.models.enums import SpeakingSubmissionStatus, UserRole
    from app.services.speaking.pipeline import process_speaking_submission
    from app.services.speaking.vosk_transcription_service import TranscriptResult, TranscriptWord
    from tests.unit.test_scoring_execution import make_eval
    from tests.unit.test_speaking_pipeline_selectable import _db, _sub

    flags = AiScoringFlags(run_persistence=False, model_selection=False, teacher_self_scoring=False, teacher_rescore=False, free_topic_sharing=False)
    tr = TranscriptResult(text=" ".join(["word"] * 40), words=[TranscriptWord(word="word", start=0.0, end=0.4, confidence=0.9) for _ in range(40)])
    for evaluation, expected_used, status in ((make_eval(3.5, 2.5, 3.5, 2.5), 0, SpeakingSubmissionStatus.FAILED), (make_eval(), 1, SpeakingSubmissionStatus.COMPLETED)):
        sub = _sub()
        sub.user_id = uuid.UUID(str(uuid.uuid4()))
        uid = str(sub.user_id)
        redis_clean.append(uid)
        db = _db(sub, UserRole.STUDENT)
        with patch("app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw"), patch("app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav")), \
             patch("app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)), patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0), \
             patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=tr)), patch("app.services.speaking.pipeline.evaluate_speaking", AsyncMock(return_value=evaluation)), \
             patch("app.services.speaking.pipeline.get_flags", MagicMock(return_value=flags)),              patch("app.services.speaking.pipeline._still_processing", AsyncMock(return_value=True)):   # F-4 row-lock guard needs a real session; the unit conftest neutralises it the same way
            await process_speaking_submission(db, submission_id=sub.id)
        assert sub.status == status and await used(uid) == expected_used
