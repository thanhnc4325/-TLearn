"""Review stage of Speaking submissions on real PostgreSQL (scratch only, synthetic accounts): routing, reviews, decisions, recovery, audit and isolation from Production training.
The AI result is written here as the speaking pipeline writes it; the REAL Vosk + Qwen3 run is remediation/unified_workflow_20261216/tools/e2e_browser.mjs."""
import hashlib
import importlib
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from conftest import SCRATCH
from consent_helpers import new_submission
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.session import get_db
from app.models.enums import AccountStatus, SpeakingSubmissionStatus, UserRole
from app.services import consent_service
from app.services.speaking_review import domain, hooks, service
from app.services.training_data.queries import student_ref

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
EVALUATION = {
    "overall_score": 71.0, "max_score": 100.0, "overall_feedback": "Bài nói rõ ý.", "grammar_notes": [], "vocabulary_notes": [], "fluency_notes": [], "corrected_version": "x", "strengths": ["a"], "suggestions": ["b"],
    "rubric_breakdown": [{"category": c, "score": s, "max_score": m, "feedback": "ok"} for c, s, m in (("content", 30.0, 40.0), ("grammar", 17.0, 25.0), ("vocabulary", 14.0, 20.0), ("fluency", 10.0, 15.0))],
}
REVIEW = {"content": 28, "grammar": 18.5, "vocabulary": 13, "fluency": 11, "labels": ["ai_score_too_high", "transcript_accurate"], "explanation": "Nội dung chưa đủ ví dụ.", "feedback": "Hãy thêm hai ví dụ cụ thể."}


@pytest.fixture
async def maint():
    """Maintenance identity (the fixture DSN of the harness): the application role must not be able to write the configuration."""
    engine = create_async_engine(os.environ["ACCTDEL_FIXTURE_DSN"].replace("postgresql://", "postgresql+asyncpg://"))
    yield engine
    await engine.dispose()


async def configure(maint, teacher, admin, *, enabled=True):
    async with maint.begin() as c:
        await c.execute(text("insert into speaking_review_routing (enabled, teacher_id, admin_id, enrol_from, reason) values (:e, :t, :a, now() - interval '1 minute', 'scratch test')"), {"e": enabled, "t": teacher.id, "a": admin.id})


@pytest.fixture
async def people(db, make_user, maint, monkeypatch):
    monkeypatch.setattr(get_settings(), "consent_enforcement_enabled", True)
    out = {}
    for key, role in (("student", UserRole.STUDENT), ("student2", UserRole.STUDENT), ("teacher", UserRole.TEACHER), ("other_teacher", UserRole.TEACHER), ("admin", UserRole.ADMIN), ("other_admin", UserRole.ADMIN)):
        u = await make_user(role, labeling=False)
        u.account_status = AccountStatus.ACTIVE
        out[key] = u
    await db.commit()
    for k in ("student", "student2"):                                   # ONLY the service-processing consent: the review must work without any AI-training consent
        await consent_service.record(db, out[k], "service_processing", "granted", "login")
    await db.commit()
    db.expunge_all()                                                    # plain detached objects: a rollback in a test must not expire them
    await configure(maint, out["teacher"], out["admin"])
    yield out
    await configure(maint, out["teacher"], out["admin"], enabled=False)


def build_app(*, training_data: bool) -> FastAPI:
    """The REAL api router, assembled by router.py itself for this value of TRAINING_DATA_API_ENABLED (every other setting unchanged)."""
    import app.api.v1.router as router_mod
    import app.core.config as config

    settings, original = get_settings().model_copy(update={"training_data_api_enabled": training_data}), config.get_settings
    config.get_settings = lambda: settings
    try:
        api = importlib.reload(router_mod).api_router
    finally:
        config.get_settings = original
        importlib.reload(router_mod)
    built = FastAPI()
    built.include_router(api, prefix="/api/v1")
    return built


@pytest.fixture
def client_for(db_engine, monkeypatch):
    """client_for(training_data=...)(user): real HTTP requests with a real signed token of that user."""
    from app.core import rate_limit

    monkeypatch.setattr(rate_limit, "_redis", None)                     # the shared client belongs to the event loop of the test that created it
    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    async def _db():
        async with factory() as s:
            yield s

    def _for(*, training_data: bool):
        app = build_app(training_data=training_data)
        app.dependency_overrides[get_db] = _db

        @asynccontextmanager
        async def _as(user):
            headers = {"Authorization": f"Bearer {create_access_token(user_id=str(user.id), role=user.role.value)}"} if user else {}
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t/api/v1", headers=headers) as c:
                yield c

        return _as

    return _for


@pytest.fixture
def client(client_for):
    return client_for(training_data=True)


async def submit(db, student, *, status=SpeakingSubmissionStatus.PROCESSING):
    """The state right after POST /speaking/submissions: row + review row in ONE transaction."""
    s = new_submission(db, student, status=SpeakingSubmissionStatus.PROCESSING)
    await db.flush()
    await hooks.enrol_in_transaction(db, submission_id=s.id, student_id=student.id, model_option_id=None)
    await db.commit()
    if status != SpeakingSubmissionStatus.PROCESSING:
        await finish(db, s.id, status)
    return s.id


async def finish(db, sid, status=SpeakingSubmissionStatus.COMPLETED, error=None):
    """What the pipeline commits, followed by the worker's routing hook."""
    await service.mark_processing(db, sid)
    ok = status == SpeakingSubmissionStatus.COMPLETED
    await db.execute(text("update speaking_submissions set status = cast(:s as speaking_submission_status), evaluation = cast(:e as jsonb), transcript_text = 'hello this is my answer', processing_error = :p where id = :i"),
                     {"s": status.value, "e": json.dumps(EVALUATION) if ok else None, "p": error, "i": sid})
    await db.commit()
    return await service.advance(db, sid)


async def events(db, sid):
    return [r[0] for r in (await db.execute(text("select to_status from speaking_review_events where submission_id = :i order by seq"), {"i": sid})).all()]


async def status_of(db, sid):
    s = await db.scalar(text("select status from speaking_reviews where submission_id = :i"), {"i": sid})
    await db.commit()
    return s


TRAINING_TABLES = ("training_samples", "training_consents", "training_participation", "training_review_claims", "training_sample_annotations", "training_gold_evaluations", "training_dataset_versions", "ai_training_jobs")


async def snapshot(db, users):
    n = {t: await db.scalar(text(f"select count(*) from {t}")) for t in TRAINING_TABLES}
    n["consents"] = await db.scalar(text("select count(*) from user_consents where user_id = any(:u)"), {"u": [u.id for u in users]})
    await db.commit()
    return n


# ------------------------------------------------------------------------------------------------ the complete path
async def test_the_complete_workflow_is_automatic_audited_and_separate_from_training(db, people, client):
    p = people
    before = await snapshot(db, p.values())
    sid = await submit(db, p["student"])
    assert await status_of(db, sid) == "SUBMITTED"
    assert await finish(db, sid) == "WAITING_FOR_TEACHER"                        # no manual share by the Student
    async with client(p["student"]) as s, client(p["teacher"]) as t, client(p["admin"]) as a:
        mine = (await s.get(f"/speaking/submissions/{sid}/review")).json()
        assert mine["status"] == "WAITING_FOR_TEACHER" and mine["ai"]["evaluation"]["overallScore"] == 71.0 and mine["ai"]["model"]["name"] == "qwen3:8b" and mine["teacherReview"] is None
        q = (await t.get("/teacher/speaking-reviews")).json()
        item = next(i for i in q["items"] if i["submissionId"] == str(sid))
        assert item["open"] and item["studentRef"] == student_ref(p["student"].id)
        detail = await t.get(f"/teacher/speaking-reviews/{sid}")
        assert str(p["student"].id) not in detail.text and p["student"].email not in detail.text
        audio = await t.get(f"/teacher/speaking-reviews/{sid}/audio")
        assert audio.status_code == 200 and audio.content[:4] == b"RIFF"
        assert (await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json=REVIEW)).status_code == 409           # must be opened first
        assert (await t.post(f"/teacher/speaking-reviews/{sid}/start")).json()["status"] == "TEACHER_REVIEWING"
        assert (await t.post(f"/teacher/speaking-reviews/{sid}/start")).json()["status"] == "TEACHER_REVIEWING"    # idempotent
        r = await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json=REVIEW)
        assert r.json() == {"status": "WAITING_FOR_ADMIN"}              # routed to the Admin by itself
        assert (await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json=REVIEW)).status_code == 409           # never twice
        assert (await s.get(f"/speaking/submissions/{sid}/review")).json()["teacherReview"] is None                           # not released before the Admin decides
        d = (await a.get(f"/admin/speaking-reviews/{sid}")).json()
        assert d["reviews"][0]["overall"] == 70.5 and d["reviews"][0]["labelType"] == "SINGLE_TEACHER_REVIEW" and d["reviews"][0]["difference"] == {"content": -2, "grammar": 1.5, "vocabulary": -1, "fluency": 1, "total": -0.5}
        assert d["ai"]["evaluation"]["overallScore"] == 71.0
        assert (await a.get(f"/admin/speaking-reviews/{sid}/audio")).status_code == 200
        assert (await a.post(f"/admin/speaking-reviews/{sid}/decision", json={"decision": "APPROVE"})).status_code == 409
        assert (await a.post(f"/admin/speaking-reviews/{sid}/start")).json()["status"] == "ADMIN_REVIEWING"
        assert (await a.post(f"/admin/speaking-reviews/{sid}/decision", json={"decision": "APPROVE"})).json()["status"] == "ADMIN_APPROVED"
        assert (await a.post(f"/admin/speaking-reviews/{sid}/decision", json={"decision": "REJECT", "explanation": "đổi ý sau khi duyệt"})).status_code == 409
        fin = (await s.get(f"/speaking/submissions/{sid}/review")).json()
        assert fin["status"] == "ADMIN_APPROVED" and fin["teacherReview"]["overall"] == 70.5 and "explanation" not in fin["teacherReview"] and fin["ai"]["evaluation"]["overallScore"] == 71.0
        assert [x["status"] for x in fin["timeline"]] == await events(db, sid)
        o = (await a.get("/admin/speaking-reviews/overview")).json()
        assert o["groups"]["approved"] >= 1 and o["teacherAvailable"] and o["adminAvailable"] and o["production"] == {"autoSubmission": False, "reconciliation": False}
    assert await events(db, sid) == ["SUBMITTED", "AI_PROCESSING", "AI_EVALUATED", "WAITING_FOR_TEACHER", "TEACHER_REVIEWING", "TEACHER_REVIEW_COMPLETED", "WAITING_FOR_ADMIN", "ADMIN_REVIEWING", "ADMIN_APPROVED"]
    assert await snapshot(db, p.values()) == before                              # no training row, no consent row, no job: nothing at all


async def test_request_revision_goes_back_to_the_same_teacher_and_keeps_both_rounds(db, people, client):
    p = people
    sid = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED)
    async with client(p["student"]) as s, client(p["teacher"]) as t, client(p["admin"]) as a:
        await t.post(f"/teacher/speaking-reviews/{sid}/start")
        await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json=REVIEW)
        await a.post(f"/admin/speaking-reviews/{sid}/start")
        assert (await a.post(f"/admin/speaking-reviews/{sid}/decision", json={"decision": "REQUEST_REVISION"})).status_code == 422      # a reason is required
        assert (await a.post(f"/admin/speaking-reviews/{sid}/decision", json={"decision": "REQUEST_REVISION", "explanation": "Cần giải thích điểm ngữ pháp."})).json()["status"] == "REVISION_REQUESTED"
        assert (await s.get(f"/speaking/submissions/{sid}/review")).json()["status"] == "TEACHER_REVIEWING"                                        # the staff exchange is not shown to the Student
        td = (await t.get(f"/teacher/speaking-reviews/{sid}")).json()
        assert td["canReview"] and td["decisions"][0]["explanation"] == "Cần giải thích điểm ngữ pháp."
        await t.post(f"/teacher/speaking-reviews/{sid}/start")
        assert (await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json={**REVIEW, "grammar": 15})).json()["status"] == "WAITING_FOR_ADMIN"
        await a.post(f"/admin/speaking-reviews/{sid}/start")
        assert (await a.post(f"/admin/speaking-reviews/{sid}/decision", json={"decision": "REJECT", "explanation": "Âm thanh không đạt yêu cầu."})).json()["status"] == "ADMIN_REJECTED"
        d = (await a.get(f"/admin/speaking-reviews/{sid}")).json()
        assert [r["round"] for r in d["reviews"]] == [1, 2] and [x["decision"] for x in d["decisions"]] == ["REQUEST_REVISION", "REJECT"]
        fin = (await s.get(f"/speaking/submissions/{sid}/review")).json()
        assert fin["status"] == "ADMIN_REJECTED" and fin["teacherReview"] is None and fin["adminDecision"]["explanation"] == "Âm thanh không đạt yêu cầu."


async def test_after_a_rejection_the_student_reads_the_admin_reason_and_the_teacher_feedback_and_nothing_internal(db, people, client):
    p = people
    sid = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED)
    first, last = "Nhận xét vòng một cho học viên.", "Em hãy nói chậm hơn và thêm một ví dụ."
    secret = "Ghi chú nội bộ: nghi AI chấm sai."
    async with client(p["student"]) as s, client(p["student2"]) as s2, client(p["teacher"]) as t, client(p["admin"]) as a:
        async def review():
            return (await s.get(f"/speaking/submissions/{sid}/review")).json()

        for round_, feedback in enumerate((first, last)):
            await t.post(f"/teacher/speaking-reviews/{sid}/start")
            assert (await review())["teacherFeedback"] is None
            await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json={**REVIEW, "explanation": secret, "feedback": feedback})
            assert (await review())["teacherFeedback"] is None                          # nothing is released before the Admin decides
            await a.post(f"/admin/speaking-reviews/{sid}/start")
            decision = {"decision": "REJECT", "explanation": "Bài nói chưa đúng chủ đề."} if round_ else {"decision": "REQUEST_REVISION", "explanation": "Admin yêu cầu chấm lại điểm ngữ pháp."}
            await a.post(f"/admin/speaking-reviews/{sid}/decision", json=decision)
        raw = (await s.get(f"/speaking/submissions/{sid}/review"))
        fin = raw.json()
        assert fin["status"] == "ADMIN_REJECTED" and fin["adminDecision"]["explanation"] == "Bài nói chưa đúng chủ đề."
        assert set(fin["teacherFeedback"]) == {"feedback", "submittedAt"} and fin["teacherFeedback"]["feedback"] == last and fin["teacherReview"] is None
        assert set(fin) == {"submissionId", "topic", "submittedAt", "status", "transcript", "durationSeconds", "ai", "failure", "teacherReview", "teacherFeedback", "adminDecision", "timeline"}
        assert set(fin["adminDecision"]) == {"decision", "explanation", "decidedAt"}
        for hidden in (secret, first, "Admin yêu cầu chấm lại", domain.LABELS["ai_score_too_high"], "ai_score_too_high", "SINGLE_TEACHER_REVIEW", "difference", str(p["teacher"].id), str(p["admin"].id), p["teacher"].email, "fullName"):
            assert hidden not in raw.text, hidden
        assert (await s2.get(f"/speaking/submissions/{sid}/review")).status_code == 404 and (await t.get(f"/speaking/submissions/{sid}/review")).status_code in (403, 404)


async def test_an_approved_submission_keeps_the_released_teacher_review_and_has_no_separate_feedback(db, people, client):
    p = people
    sid = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED)
    async with client(p["student"]) as s, client(p["teacher"]) as t, client(p["admin"]) as a:
        await t.post(f"/teacher/speaking-reviews/{sid}/start")
        await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json=REVIEW)
        await a.post(f"/admin/speaking-reviews/{sid}/start")
        await a.post(f"/admin/speaking-reviews/{sid}/decision", json={"decision": "APPROVE"})
        fin = (await s.get(f"/speaking/submissions/{sid}/review")).json()
        assert fin["teacherFeedback"] is None and fin["teacherReview"]["feedback"] == REVIEW["feedback"] and "explanation" not in fin["teacherReview"]


async def test_the_verification_words_are_found_through_the_sealed_capture_of_exactly_this_audio(db, people):
    """The lookup of the pipeline, as the application role, on the real capture tables."""
    from app.services.speaking.scoring_input import challenge_of

    p, audio = people, uuid.uuid4().bytes * 20
    session = await db.scalar(text("insert into capture_sessions (user_id, challenge_words) values (:u, :w) returning id"), {"u": p["student"].id, "w": ["orange", "garden", "mirror", "pepper"]})
    await db.execute(text("insert into capture_chunks (session_id, seq, byte_len, sha256, cum_bytes) values (:s, 0, 100, :h, 0)"), {"s": session, "h": hashlib.sha256(audio).hexdigest()})
    await db.execute(text("insert into capture_finishes (session_id, user_id, chunk_count, audio_sha256) values (:s, :u, 1, :h)"), {"s": session, "u": p["student"].id, "h": hashlib.sha256(audio).hexdigest()})
    await db.commit()
    assert await challenge_of(db, user_id=p["student"].id, audio=audio) == ["orange", "garden", "mirror", "pepper"]
    assert await challenge_of(db, user_id=p["student2"].id, audio=audio) is None and await challenge_of(db, user_id=p["student"].id, audio=audio + b"x") is None


async def test_everybody_sees_which_words_the_ai_did_not_grade_next_to_the_complete_transcript(db, people, client):
    p = people
    sid = await submit(db, p["student"])
    await service.mark_processing(db, sid)
    await db.execute(text("update speaking_submissions set status = 'completed', evaluation = cast(:e as jsonb), transcript_text = 'lamb and app kid hello this is my answer' where id = :i"),
                     {"i": sid, "e": json.dumps({**EVALUATION, "scoring_input": {"excluded_words": ["lamb", "and", "app", "kid"], "reason": "capture_verification_words"}})})
    await db.commit()
    assert await service.advance(db, sid) == "WAITING_FOR_TEACHER"
    async with client(p["student"]) as s, client(p["teacher"]) as t, client(p["admin"]) as a:
        for r in (await s.get(f"/speaking/submissions/{sid}/review"), await t.get(f"/teacher/speaking-reviews/{sid}"), await a.get(f"/admin/speaking-reviews/{sid}")):
            assert r.json()["ai"]["excludedWords"] == ["lamb", "and", "app", "kid"] and r.json()["transcript"].startswith("lamb and app kid")


# ------------------------------------------------------------------------------------------------ who may see and do what
async def test_only_the_designated_people_and_the_owner_have_access(db, people, client):
    p = people
    sid = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED)
    for who in ("other_teacher", "student"):
        async with client(p[who]) as c:
            assert (await c.get("/teacher/speaking-reviews")).status_code == 403 and (await c.post(f"/teacher/speaking-reviews/{sid}/start")).status_code == 403
            assert (await c.get("/admin/speaking-reviews/overview")).status_code == 403
    async with client(p["other_admin"]) as c:
        for path in ("/admin/speaking-reviews/overview", f"/admin/speaking-reviews/{sid}", f"/admin/speaking-reviews/{sid}/audio"):
            assert (await c.get(path)).status_code == 403
    async with client(p["student2"]) as c:
        for path in (f"/speaking/submissions/{sid}/review", f"/speaking/submissions/{sid}/audio"):
            assert (await c.get(path)).status_code == 404
        assert (await c.post(f"/speaking/submissions/{sid}/retry-scoring")).status_code == 404
        assert str(sid) not in (await c.get("/speaking/submissions/history")).text
    async with client(p["admin"]) as c:
        assert (await c.post(f"/admin/speaking-reviews/{sid}/start")).status_code == 404                          # not yet routed to the Admin


async def test_invalid_reviews_are_refused_and_change_nothing(db, people, client):
    sid = await submit(db, people["student"], status=SpeakingSubmissionStatus.COMPLETED)
    async with client(people["teacher"]) as t:
        await t.post(f"/teacher/speaking-reviews/{sid}/start")
        for bad in ({"content": 41}, {"fluency": -1}, {"labels": []}, {"labels": ["gold"]}, {"labels": ["ai_score_agree", "ai_score_too_low"]}, {"explanation": "ngắn"}, {"feedback": " " * 20}):
            assert (await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json={**REVIEW, **bad})).status_code == 422, bad
    assert await status_of(db, sid) == "TEACHER_REVIEWING"
    assert await db.scalar(text("select count(*) from speaking_review_assessments where submission_id = :i"), {"i": sid}) == 0


# ------------------------------------------------------------------------------------------------ participation and consent
async def test_every_student_participates_without_any_enrolment_and_withdrawing_ai_training_changes_nothing(db, people, client):
    st = people["student"]
    await consent_service.record(db, st, "ai_training", "granted", "settings")
    await db.commit()
    async with client(st) as s:
        r = await s.post("/auth/consents/withdraw", json={"consentType": "ai_training"})
        assert r.status_code == 200 and r.json()["missing"] == []
        assert (await s.get("/speaking/submissions/history")).status_code == 200
    sid = await submit(db, st, status=SpeakingSubmissionStatus.COMPLETED)
    assert await status_of(db, sid) == "WAITING_FOR_TEACHER"
    assert domain.is_routed(UserRole.STUDENT, enabled=True) and not domain.is_routed(UserRole.TEACHER, enabled=True) and not domain.is_routed(UserRole.STUDENT, enabled=False)


async def test_service_processing_consent_is_still_enforced(db, people, client):
    st = people["student"]
    sid = await submit(db, st, status=SpeakingSubmissionStatus.COMPLETED)
    async with client(st) as s, client(people["teacher"]) as t:
        assert (await s.post("/auth/consents/withdraw", json={"consentType": "service_processing"})).json()["missing"] == ["service_processing"]
        assert (await s.get(f"/speaking/submissions/{sid}/review")).status_code == 403
        assert (await t.get(f"/teacher/speaking-reviews/{sid}/audio")).status_code == 403
        assert (await t.post(f"/teacher/speaking-reviews/{sid}/start")).status_code == 403
    sid2 = await submit(db, st, status=SpeakingSubmissionStatus.COMPLETED)
    assert await status_of(db, sid2) == "TEACHER_ASSIGNMENT_FAILED"
    await consent_service.record(db, st, "service_processing", "granted", "reconsent")
    await db.commit()
    await service.sweep(db)
    assert await status_of(db, sid2) == "WAITING_FOR_TEACHER"


# ------------------------------------------------------------------------------------------------ failures and recovery
async def test_an_ai_failure_is_not_routed_is_visible_and_can_be_retried_once_per_click(db, people, client, monkeypatch):
    from app.workers import pool

    queued = []

    class Pool:
        async def enqueue_job(self, *a):
            queued.append(a)

    async def _pool():
        return Pool()

    monkeypatch.setattr(pool, "get_arq_pool", _pool)
    p = people
    sid = await submit(db, p["student"])
    assert await finish(db, sid, SpeakingSubmissionStatus.FAILED, "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau.") == "AI_FAILED"
    async with client(p["student"]) as s, client(p["teacher"]) as t, client(p["admin"]) as a:
        mine = (await s.get(f"/speaking/submissions/{sid}/review")).json()
        assert mine["failure"] == {"message": "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau.", "canRetry": True} and mine["ai"] is None
        assert str(sid) not in (await t.get("/teacher/speaking-reviews")).text                                     # a failure never reaches the Teacher as a result
        assert str(sid) in (await a.get("/admin/speaking-reviews", params={"group": "ai_failed"})).text
        assert (await s.post(f"/speaking/submissions/{sid}/retry-scoring")).json()["status"] == "AI_PROCESSING"
        assert (await s.post(f"/speaking/submissions/{sid}/retry-scoring")).json()["status"] == "AI_PROCESSING"
        assert len(queued) == 1 and queued[0][:2] == ("evaluate_speaking_submission_task", str(sid))               # the second click queued nothing
    assert await finish(db, sid) == "WAITING_FOR_TEACHER"
    assert await events(db, sid) == ["SUBMITTED", "AI_PROCESSING", "AI_FAILED", "AI_PROCESSING", "AI_EVALUATED", "WAITING_FOR_TEACHER"]


async def test_a_recording_problem_is_not_retryable_and_a_dead_queue_leaves_an_honest_state(db, people, client, monkeypatch):
    from app.workers import pool

    async def _down():
        raise ConnectionError("redis down")

    monkeypatch.setattr(pool, "get_arq_pool", _down)
    bad = await submit(db, people["student"])
    await finish(db, bad, SpeakingSubmissionStatus.FAILED, "Nội dung ghi âm quá ngắn để chấm điểm (nhận dạng được 1 từ, cần tối thiểu 3 từ).")
    ai = await submit(db, people["student"])
    await finish(db, ai, SpeakingSubmissionStatus.FAILED, "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau.")
    async with client(people["student"]) as s:
        assert (await s.get(f"/speaking/submissions/{bad}/review")).json()["failure"]["canRetry"] is False and (await s.post(f"/speaking/submissions/{bad}/retry-scoring")).status_code == 409
        assert (await s.post(f"/speaking/submissions/{ai}/retry-scoring")).status_code == 503
        assert (await s.get(f"/speaking/submissions/{ai}/review")).json()["failure"]["canRetry"] is True


@pytest.mark.parametrize("role", ["teacher", "admin"])
async def test_an_unavailable_designated_person_is_a_clear_error_and_nothing_is_lost(db, people, client, maint, role):
    p = people
    person = p[role]

    async def active(on):
        async with maint.begin() as c:
            await c.execute(text("update users set is_active = :v where id = :i"), {"v": on, "i": person.id})

    sid = await submit(db, p["student"])
    if role == "admin":
        await finish(db, sid)
        async with client(p["teacher"]) as t:
            await t.post(f"/teacher/speaking-reviews/{sid}/start")
            await active(False)
            assert (await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json=REVIEW)).json()["status"] == "ADMIN_ASSIGNMENT_FAILED"
    else:
        await active(False)
        assert await finish(db, sid) == "TEACHER_ASSIGNMENT_FAILED"
    row = (await db.execute(text("select failure_code, failure_message from speaking_reviews where submission_id = :i"), {"i": sid})).one()
    assert row.failure_code == f"{role}_unavailable" and row.failure_message
    await active(True)
    await service.sweep(db)
    assert await status_of(db, sid) == f"WAITING_FOR_{role.upper()}"
    if role == "teacher":                                                    # disabled while the work was waiting: it becomes visible, then recovers
        await active(False)
        await service.sweep(db)
        assert await status_of(db, sid) == "TEACHER_ASSIGNMENT_FAILED"
        await active(True)
        async with client(p["admin"]) as a:
            assert (await a.get("/admin/speaking-reviews/overview")).json()["groups"]["assignment_failed"] >= 1
            assert (await a.post(f"/admin/speaking-reviews/{sid}/recover")).json()["status"] == "WAITING_FOR_TEACHER"


async def test_the_sweep_repairs_lost_steps_and_is_idempotent(db, people):
    st = people["student"]
    s = new_submission(db, st, status=SpeakingSubmissionStatus.PROCESSING)   # never enrolled (the request path failed) and scored meanwhile
    await db.commit()
    await db.execute(text("update speaking_submissions set status = 'completed', evaluation = cast(:e as jsonb) where id = :i"), {"e": json.dumps(EVALUATION), "i": s.id})
    await db.commit()
    await service.sweep(db)
    assert await status_of(db, s.id) == "WAITING_FOR_TEACHER"
    n = len(await events(db, s.id))
    await service.sweep(db)
    await service.advance(db, s.id)
    assert len(await events(db, s.id)) == n and await db.scalar(text("select count(*) from speaking_reviews where submission_id = :i"), {"i": s.id}) == 1


async def test_older_submissions_and_teacher_recordings_are_never_enrolled(db, people):
    old = new_submission(db, people["student"], submitted_at=datetime.now(UTC) - timedelta(hours=2))
    own = new_submission(db, people["teacher"])
    await db.commit()
    await service.sweep(db)
    assert await db.scalar(text("select count(*) from speaking_reviews where submission_id = any(:i)"), {"i": [old.id, own.id]}) == 0


async def test_disabled_routing_enrols_nobody(db, people, maint):
    await configure(maint, people["teacher"], people["admin"], enabled=False)
    sid = await submit(db, people["student"])
    assert await status_of(db, sid) is None and await service.sweep(db) == {"enabled": False}


# ------------------------------------------------------------------------------------------------ the database refuses what the service must never do
async def test_database_guards(db, people, maint):
    p = people
    sid = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED)

    async def refused(sql, **params):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"i": sid, **params})
        await db.rollback()

    await refused("update speaking_reviews set ai_model = '{\"name\": \"other\"}'::jsonb where submission_id = :i")            # the provenance of the AI result is immutable
    await refused("update speaking_reviews set status = 'ADMIN_APPROVED' where submission_id = :i")                              # no shortcut through the graph
    await refused("update speaking_reviews set status = 'TEACHER_REVIEWING', teacher_id = :t where submission_id = :i", t=p["other_teacher"].id)
    await refused("delete from speaking_reviews where submission_id = :i")
    await refused("update speaking_review_events set to_status = 'ADMIN_APPROVED' where submission_id = :i")
    await refused("delete from speaking_review_events where submission_id = :i")
    await refused("insert into speaking_review_routing (enabled, reason) values (false, 'app role must not write')")               # the app cannot change the designation
    await refused("insert into speaking_review_assessments (submission_id, review_round, teacher_id, label_type, content, grammar, vocabulary, fluency, labels, explanation, feedback) "
                  "values (:i, 1, :t, 'GOLD_LABEL', 1, 1, 1, 1, '[\"off_topic\"]', 'explanation', 'feedback 123')", t=p["teacher"].id)
    await db.execute(text("update speaking_reviews set status = 'TEACHER_REVIEWING' where submission_id = :i"), {"i": sid})
    await refused("update speaking_reviews set status = 'TEACHER_REVIEW_COMPLETED' where submission_id = :i")                    # no completed review without a review
    with pytest.raises(DBAPIError):
        async with maint.begin() as c:                                                                                           # even maintenance cannot designate a wrong role
            await c.execute(text("insert into speaking_review_routing (enabled, teacher_id, admin_id, reason) values (true, :t, :a, 'wrong role')"), {"t": p["student"].id, "a": p["admin"].id})


async def test_unknown_submission_is_404(people, client):
    n = uuid.uuid4()
    for who, path in (("student", f"/speaking/submissions/{n}/review"), ("teacher", f"/teacher/speaking-reviews/{n}"), ("admin", f"/admin/speaking-reviews/{n}")):
        async with client(people[who]) as c:
            assert (await c.get(path)).status_code == 404


# ------------------------------------------------------------------------------------------------ one workflow, one score, separate dataset eligibility
async def test_there_is_no_demo_api():
    for flag in (False, True):
        paths = list(build_app(training_data=flag).openapi()["paths"])
        assert paths and not [p for p in paths if "/demo" in p]


# ------------------------------------------------------------------------------------------------ TRAINING_DATA_API_ENABLED
def operations(*, training_data):
    return {(m.upper(), p.removeprefix("/api/v1")) for p, ops in build_app(training_data=training_data).openapi()["paths"].items() for m in ops}


def fill(path, value):
    return re.sub(r"\{[^}]+\}", str(value), path)


async def test_with_the_flag_off_the_whole_review_still_works(db, people, client_for):
    """Owner decision 2026-12-16: the flag never blocks Speaking -> Teacher -> Admin."""
    p, off = people, client_for(training_data=False)
    sid = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED)
    async with off(p["teacher"]) as t, off(p["admin"]) as a, off(p["student"]) as s:
        assert str(sid) in (await t.get("/teacher/speaking-reviews")).text
        assert (await t.post(f"/teacher/speaking-reviews/{sid}/start")).json()["status"] == "TEACHER_REVIEWING"
        assert (await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json=REVIEW)).json()["status"] == "WAITING_FOR_ADMIN"
        assert (await a.post(f"/admin/speaking-reviews/{sid}/start")).json()["status"] == "ADMIN_REVIEWING"
        assert (await a.post(f"/admin/speaking-reviews/{sid}/decision", json={"decision": "APPROVE"})).json()["status"] == "ADMIN_APPROVED"
        final = (await s.get(f"/speaking/submissions/{sid}/review")).json()
        assert final["status"] == "ADMIN_APPROVED" and final["teacherReview"] is not None
        assert (await a.get(f"/admin/speaking-reviews/{sid}")).json()["stages"] == {"submitted": True, "aiScored": True, "teacherReviewed": True, "adminApproved": True,
                                                                                  "datasetEligible": False, "ingested": False, "usedInTraining": False}


async def test_with_the_flag_off_no_dataset_or_training_data_route_can_be_called_directly(people, client_for):
    """Every operation that only exists with the flag ON (read from the real schema, so a new route is covered automatically), called with valid tokens."""
    gated = operations(training_data=True) - operations(training_data=False)
    assert len(gated) > 40 and all("training" in path for _, path in gated)
    assert {"/admin/training-data/datasets", "/admin/training-data/overview", "/teacher/training-data/student-queue"} <= {path for _, path in gated}
    assert not [path for _, path in gated if "speaking-reviews" in path]
    off = client_for(training_data=False)
    for who in ("admin", "teacher", "student", None):
        async with off(people[who] if who else None) as c:
            for method, path in sorted(gated):
                r = await c.request(method, fill(path, uuid.uuid4()), json={})
                assert r.status_code in (404, 405) and r.json()["detail"] in ("Not Found", "Method Not Allowed"), (method, path, who, r.status_code)


async def test_the_review_routes_keep_their_role_checks_whatever_the_flag(db, people, client_for):
    sid = await submit(db, people["student"], status=SpeakingSubmissionStatus.COMPLETED)
    before = await events(db, sid)
    calls = sorted(o for o in operations(training_data=False) if "speaking-reviews" in o[1])
    assert len(calls) == 12
    body = {"assessment": REVIEW, "decision": {"decision": "APPROVE"}}
    for flag in (False, True):
        as_ = client_for(training_data=flag)
        for method, path in calls:
            area = "teacher" if path.startswith("/teacher") else "admin"
            for who in (None, "student", "teacher", "admin", "other_teacher", "other_admin"):
                if who == area:
                    continue
                async with as_(people[who] if who else None) as c:
                    r = await c.request(method, fill(path, sid), json=body.get(path.rsplit("/", 1)[-1]))
                    assert r.status_code in ((401, 403) if who is None else (403,)), (flag, method, path, who, r.status_code)
    await db.rollback()
    assert await events(db, sid) == before


async def test_speaking_and_ai_scoring_do_not_depend_on_the_flag(db, people, client_for, monkeypatch):
    from app.workers import pool

    queued = []

    class Pool:
        async def enqueue_job(self, *a):
            queued.append(a)

    async def _pool():
        return Pool()

    monkeypatch.setattr(pool, "get_arq_pool", _pool)
    p = people
    assert get_settings().training_data_api_enabled is False                      # the pipeline hooks and services below run with the flag OFF
    good, failed = await submit(db, p["student"]), await submit(db, p["student"])
    assert await finish(db, good) == "WAITING_FOR_TEACHER"                        # scored and routed to the Teacher
    assert await finish(db, failed, SpeakingSubmissionStatus.FAILED, "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau.") == "AI_FAILED"
    async with client_for(training_data=False)(p["student"]) as s:
        assert (await s.get(f"/speaking/submissions/{good}/review")).json()["ai"]["evaluation"]["overallScore"] == 71
        assert {i["id"]: i["overallScore"] for i in (await s.get("/speaking/submissions/history")).json()["items"]}[str(good)] == 71
        assert (await s.post(f"/speaking/submissions/{failed}/retry-scoring")).json()["status"] == "AI_PROCESSING" and len(queued) == 1
    async with client_for(training_data=False)(p["teacher"]) as t:
        assert str(good) in (await t.get("/teacher/speaking-reviews")).text


async def test_the_open_review_workflow_opens_neither_ingestion_nor_training(db, people, client):
    """Flag ON, routing ON, a submission approved end to end: no sample, no dataset member, no job, and the automatic submission still refuses by its own flag."""
    from app.services.training_data import auto_submission_service

    tables = TRAINING_TABLES + ("training_dataset_members", "training_submission_events", "ai_dataset_items", "ai_model_versions")

    async def counts():
        n = {t: await db.scalar(text(f"select count(*) from {t}")) for t in tables}
        await db.commit()
        return n

    s = get_settings().model_copy(update={"training_data_api_enabled": True})
    assert (s.training_auto_submission_enabled, s.training_reconciliation_enabled, s.training_consent_policy_approved_version) == (False, False, None)
    before, p = await counts(), people
    sid = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED)
    async with client(p["teacher"]) as t, client(p["admin"]) as a:
        for c, path, body in ((t, f"/teacher/speaking-reviews/{sid}/start", None), (t, f"/teacher/speaking-reviews/{sid}/assessment", REVIEW),
                              (a, f"/admin/speaking-reviews/{sid}/start", None), (a, f"/admin/speaking-reviews/{sid}/decision", {"decision": "APPROVE"})):
            assert (await c.post(path, json=body)).status_code == 200, path
        production = (await a.get("/admin/speaking-reviews/overview")).json()["production"]
    assert await status_of(db, sid) == "ADMIN_APPROVED" and production["autoSubmission"] is False
    assert await auto_submission_service.submit_if_eligible(db, sid) == {"outcome": "skipped", "reason": "feature_off", "sample_id": None}
    assert await counts() == before


async def test_the_speaking_history_shows_the_review_stage(db, people, client):
    sid = await submit(db, people["student"], status=SpeakingSubmissionStatus.COMPLETED)
    old = new_submission(db, people["student"], submitted_at=datetime.now(UTC) - timedelta(hours=2))
    await db.commit()
    async with client(people["student"]) as s:
        items = {i["id"]: i for i in (await s.get("/speaking/submissions/history")).json()["items"]}
    assert items[str(sid)]["reviewStatus"] == "WAITING_FOR_TEACHER" and items[str(old.id)]["reviewStatus"] is None


async def test_one_ai_score_is_stored_and_cannot_change_once_in_review(db, people):
    waiting = await submit(db, people["student"])
    await db.execute(text("update speaking_submissions set evaluation = cast(:e as jsonb), status = 'completed' where id = :i"), {"e": json.dumps(EVALUATION), "i": waiting})
    await db.commit()
    await service.advance(db, waiting)
    assert (await db.execute(text("select ai_result, student_code from speaking_reviews where submission_id = :i"), {"i": waiting})).one() == (None, None)     # no copy
    for sql in ("update speaking_reviews set ai_result = '{\"overall_score\": 100}'::jsonb where submission_id = :i", "update speaking_submissions set evaluation = '{\"overall_score\": 100}'::jsonb where id = :i", "update speaking_submissions set evaluation = null where id = :i"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"i": waiting})
        await db.rollback()
    await db.execute(text("update speaking_submissions set topic = topic where id = :i"), {"i": waiting})          # other columns are not affected
    await db.commit()


async def test_admin_approval_is_not_dataset_eligibility_and_the_reasons_are_listed(db, people, client):
    p = people
    sid = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED)
    base = "/admin/speaking-reviews"
    async with client(p["teacher"]) as t, client(p["admin"]) as a:
        await t.post(f"/teacher/speaking-reviews/{sid}/start")
        await t.post(f"/teacher/speaking-reviews/{sid}/assessment", json=REVIEW)
        await a.post(f"{base}/{sid}/start")
        assert (await a.post(f"{base}/{sid}/decision", json={"decision": "APPROVE"})).json()["status"] == "ADMIN_APPROVED"
        ds = (await a.get(f"{base}/{sid}")).json()["dataset"]
        codes = {r["code"] for r in ds["reasons"]}
        assert ds["state"] == "blocked" and ds["sampleId"] is None and {"NO_TRAINING_SAMPLE", "ADULT_NOT_VERIFIED", "STUDENT_AI_TRAINING_CONSENT_MISSING"} <= codes
        blocked = (await a.get(base, params={"group": "dataset_blocked", "pageSize": 100})).json()
        assert {i["dataset"] for i in blocked["items"]} == {"blocked"} and str(sid) in {i["submissionId"] for i in blocked["items"]}
        assert str(sid) not in {i["submissionId"] for i in (await a.get(base, params={"group": "dataset_eligible"})).json()["items"]}
        assert str(sid) in {i["submissionId"] for i in (await a.get(base, params={"group": "teacher_completed", "pageSize": 100})).json()["items"]}
        o = (await a.get(f"{base}/overview")).json()
        assert o["groups"]["dataset_eligible"] + o["groups"]["dataset_blocked"] == o["total"]
        assert (await a.get(base, params={"group": "gold"})).status_code == 422


async def test_the_teacher_who_saw_the_ai_score_cannot_give_the_blind_review(db, people, maint):
    """A training sample of the same recording (inserted by maintenance with its guards off: only the NEW guard is under test) is never offered to, or blindly scored by, the reviewing Teacher."""
    from app.models.training_data import TrainingSample
    from app.services.training_data import claims

    p = people
    sid, sample = await submit(db, p["student"], status=SpeakingSubmissionStatus.COMPLETED), uuid.uuid4()
    async with maint.begin() as c:
        await c.execute(text("set local session_replication_role = replica"))
        await c.execute(text("insert into training_samples (id, source_type, task_type, source_record_id, owner_user_id, source_group, language, audio_ref, audio_sha256, original_sha256, status) "
                             "values (:i, 'student', 'speaking_scoring', :s, :u, 'student:x', 'en', 'uploads/x.wav', repeat('a', 64), repeat('b', 64), 'pending_teacher_review')"), {"i": sample, "s": sid, "u": p["student"].id})
    row = await db.get(TrainingSample, sample)
    assert await claims.saw_ai_score(db, p["teacher"].id, row) and not await claims.saw_ai_score(db, p["other_teacher"].id, row)
    await db.commit()
    ins = text("insert into training_sample_revisions (id, sample_id, revision_no, author_user_id, independent) values (gen_random_uuid(), :s, :n, :t, :ind)")
    with pytest.raises(DBAPIError, match="saw the AI score"):
        await db.execute(ins, {"s": sample, "n": 1, "t": p["teacher"].id, "ind": True})
    await db.rollback()
    await db.execute(ins, {"s": sample, "n": 1, "t": p["other_teacher"].id, "ind": True})                          # another Teacher is unaffected
    await db.rollback()


async def test_an_approved_complete_sample_is_reported_eligible(db, people, monkeypatch):
    """`eligible` comes only from the existing ingestion checks; the version-level checks are left to the moment a version is chosen."""
    from app.services.speaking_review import eligibility

    async def _evaluate(_db, *, sample_id, version_id):  # noqa: ARG001
        return {"failed": failed}

    async def _none(*_a):
        return None

    monkeypatch.setattr(eligibility.ingestion, "evaluate", _evaluate)
    monkeypatch.setattr(eligibility.training, "_exclusion_reason", _none)
    failed = ["no_duplicate", "version_open", "not_excluded"]
    assert await eligibility._blocking_checks(db, uuid.uuid4()) == []
    failed = ["two_teacher_gold_review", "version_open"]
    assert await eligibility._blocking_checks(db, uuid.uuid4()) == ["two_teacher_gold_review"]


async def test_used_in_training_needs_a_started_job_on_a_dataset_with_this_recording(db, people, maint):
    """The last of the seven states. Synthetic dataset rows live only inside a rolled-back maintenance transaction."""
    from app.services.speaking_review import eligibility

    sid = await submit(db, people["student"], status=SpeakingSubmissionStatus.COMPLETED)
    words = f"a transcript that belongs to one recording only {sid}"
    await db.execute(text("update speaking_submissions set transcript_text = :t where id = :i"), {"t": words, "i": sid})
    await db.commit()
    async with maint.connect() as c:
        s = async_sessionmaker(c)()
        ds, v, job = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        await s.execute(text("set local session_replication_role = replica"))
        await s.execute(text("insert into ai_datasets (id, name, task, kind) values (:i, :n, 'speaking_rubric_scoring', 'synthetic_silver')"), {"i": ds, "n": str(ds)})
        await s.execute(text("insert into ai_dataset_versions (id, dataset_id, version_no, status) values (:i, :d, 1, 'draft')"), {"i": v, "d": ds})
        await s.execute(text("insert into ai_dataset_items (id, version_id, source_group, topic, transcript, label, label_kind, label_source, synthetic, item_sha256) "
                             "values (gen_random_uuid(), :v, 'g', 't', :t, '{}'::jsonb, 'silver', 'x', true, repeat('c', 64))"), {"v": v, "t": words})
        assert await eligibility.training_jobs_using(s, sid) == 0                       # being in a dataset is not being trained on
        await s.execute(text("insert into ai_training_jobs (id, dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, method, config, config_sha256, seed, status) "
                             "values (:i, :v, repeat('d', 64), 'm', 'r', 'lora', '{}'::jsonb, repeat('e', 64), 1, 'queued')"), {"i": job, "v": v})
        assert await eligibility.training_jobs_using(s, sid) == 0                       # a queued job has used nothing yet
        await s.execute(text("update ai_training_jobs set status = 'running', started_at = now() where id = :i"), {"i": job})
        assert await eligibility.training_jobs_using(s, sid) == 1
        await s.rollback()
        await s.close()
