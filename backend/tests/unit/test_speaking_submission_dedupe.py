"""Round 10: a repeated identical upload while the first is still processing creates no second submission, job or quota charge."""
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.services import speaking_service
from tests.unit.audio_fixtures import valid_audio
from tests.unit.fake_redis import FakeRedis
from tests.unit.test_speaking_service import _fake_upload_file, _make_submission, _make_user, _mock_db


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr("app.core.rate_limit.get_redis", lambda: fake)
    return fake


def _pool():
    p = MagicMock()
    p.enqueue_job = AsyncMock()
    return p


async def _submit(db, user, data, pool):
    with patch("app.services.speaking_service.storage_service.save_bytes", return_value="speaking/u/s/original.webm"), patch("app.services.speaking_service.get_arq_pool", AsyncMock(return_value=pool)):
        return await speaking_service.create_submission(db, user=user, topic="t", lesson_id=None, file=_fake_upload_file(filename="r.webm", content=data))


async def test_second_identical_upload_while_processing_returns_the_first_and_enqueues_once(redis):
    user, data, pool = _make_user(UserRole.STUDENT), valid_audio("webm"), _pool()
    db = _mock_db()
    first = await _submit(db, user, data, pool)
    prior = _make_submission(user_id=user.id, id=first.submission_id)
    db2 = _mock_db(get_by_model={"SpeakingSubmission": prior})
    second = await _submit(db2, user, data, pool)
    assert second.submission_id == first.submission_id and second.status == SpeakingSubmissionStatus.PROCESSING
    assert pool.enqueue_job.await_count == 1 and db2.add.call_count == 0          # one job, no second row


async def test_after_the_first_finished_the_same_bytes_are_a_legitimate_new_submission(redis):
    user, data, pool = _make_user(UserRole.STUDENT), valid_audio("webm"), _pool()
    first = await _submit(_mock_db(), user, data, pool)
    done = _make_submission(user_id=user.id, id=first.submission_id, status=SpeakingSubmissionStatus.COMPLETED)
    second = await _submit(_mock_db(get_by_model={"SpeakingSubmission": done}), user, data, pool)
    assert second.submission_id != first.submission_id and pool.enqueue_job.await_count == 2


async def test_a_different_user_or_different_audio_is_never_deduplicated(redis):
    a, b, pool = _make_user(UserRole.STUDENT), _make_user(UserRole.STUDENT), _pool()
    d1, d2 = valid_audio("webm", 1.0), valid_audio("webm", 1.5)
    r1 = await _submit(_mock_db(), a, d1, pool)
    r2 = await _submit(_mock_db(), b, d1, pool)            # same bytes, other user
    r3 = await _submit(_mock_db(), a, d2, pool)            # same user, other bytes
    assert len({r1.submission_id, r2.submission_id, r3.submission_id}) == 3 and pool.enqueue_job.await_count == 3


async def test_a_request_racing_the_first_gets_a_409_not_a_second_job(redis):
    user, data, pool = _make_user(UserRole.STUDENT), valid_audio("webm"), _pool()
    redis.kv[speaking_service._dedupe_key(user.id, data)] = "pending"   # the first request is still being created
    with pytest.raises(HTTPException) as e:
        await _submit(_mock_db(), user, data, pool)
    assert e.value.status_code == 409 and pool.enqueue_job.await_count == 0


async def test_a_failed_creation_releases_the_key_so_an_immediate_retry_works(redis):
    user, data = _make_user(UserRole.STUDENT), valid_audio("webm")
    bad = MagicMock()
    bad.enqueue_job = AsyncMock(side_effect=ConnectionError("queue down"))
    with pytest.raises(ConnectionError):
        await _submit(_mock_db(), user, data, bad)
    assert speaking_service._dedupe_key(user.id, data) not in redis.kv
    ok = _pool()
    await _submit(_mock_db(), user, data, ok)
    assert ok.enqueue_job.await_count == 1


async def test_redis_down_never_blocks_an_upload(monkeypatch):
    broken = FakeRedis(broken=True)
    monkeypatch.setattr("app.core.rate_limit.get_redis", lambda: broken)
    pool = _pool()
    r = await _submit(_mock_db(), _make_user(UserRole.STUDENT), valid_audio("webm"), pool)
    assert r.status == SpeakingSubmissionStatus.PROCESSING and pool.enqueue_job.await_count == 1


async def test_invalid_audio_is_refused_before_the_dedupe_key_is_taken(redis):
    user = _make_user(UserRole.STUDENT)
    with pytest.raises(HTTPException) as e:
        await _submit(_mock_db(), user, b"not audio at all" * 10, _pool())
    assert e.value.status_code == 415 and redis.kv == {}
