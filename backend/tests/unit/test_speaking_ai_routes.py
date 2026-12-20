"""HTTP-level behaviour of the model-selectable scoring routes: default-off flags, role gating, no silent ignoring of a model option, error shapes. No DB/Redis/model."""
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.v1 import speaking, speaking_ai
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import AccountStatus, UserRole
from app.schemas.speaking import SpeakingSubmissionStatusOut
from app.services.ai.model_selection import Option

FLAGS = ("AI_RUN_PERSISTENCE_ENABLED", "AI_MODEL_SELECTION_ENABLED", "TEACHER_SELF_SCORING_ENABLED", "TEACHER_RESCORE_ENABLED", "FREE_TOPIC_SHARING_ENABLED")
SELF_ON = ("AI_RUN_PERSISTENCE_ENABLED", "AI_MODEL_SELECTION_ENABLED", "TEACHER_SELF_SCORING_ENABLED")
AUDIO = {"audio_file": ("a.webm", b"x" * 10, "audio/webm")}
IDEM = {"Idempotency-Key": "abcdefgh12"}


def user(role):
    return SimpleNamespace(id=uuid.uuid4(), role=role, is_active=True, account_status=AccountStatus.ACTIVE)


def client(role, monkeypatch, on=()):
    for f in FLAGS:
        monkeypatch.delenv(f, raising=False)
    for f in on:
        monkeypatch.setenv(f, "true")
    app = FastAPI()
    app.include_router(speaking.router, prefix="/api/v1")
    app.include_router(speaking_ai.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: SimpleNamespace()
    if role is not None:
        app.dependency_overrides[get_current_user] = lambda: user(role)
    return TestClient(app, raise_server_exceptions=False)


def _cases():
    sid, tid = uuid.uuid4(), uuid.uuid4()
    return [
        ("get", "/api/v1/speaking/ai/models", UserRole.STUDENT, {}),
        ("get", "/api/v1/speaking/ai/models", UserRole.TEACHER, {}),
        ("post", "/api/v1/teacher/speaking/self-submissions", UserRole.TEACHER, {"data": {"topic": "t"}, "files": AUDIO}),
        ("post", f"/api/v1/teacher/speaking/submissions/{sid}/rescores", UserRole.TEACHER, {"json": {}, "headers": IDEM}),
        ("get", f"/api/v1/teacher/speaking/submissions/{sid}/rescores", UserRole.TEACHER, {}),
        ("get", "/api/v1/teacher/speaking/shared-with-me", UserRole.TEACHER, {}),
        ("get", f"/api/v1/speaking/submissions/{sid}/teacher-rescores", UserRole.STUDENT, {}),
        ("get", "/api/v1/speaking/share-teachers", UserRole.STUDENT, {}),
        ("get", "/api/v1/speaking/shares", UserRole.STUDENT, {}),
        ("post", f"/api/v1/speaking/submissions/{sid}/shares", UserRole.STUDENT, {"json": {"teacherId": str(tid), "days": 3}}),
        ("delete", f"/api/v1/speaking/shares/{sid}", UserRole.STUDENT, {}),
    ]


@pytest.mark.parametrize("method,path,role,kw", _cases())
def test_every_new_route_answers_404_feature_disabled_when_flags_are_off(monkeypatch, method, path, role, kw):
    r = getattr(client(role, monkeypatch), method)(path, **kw)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "feature_disabled"


def test_student_submission_with_a_model_option_is_refused_while_the_flag_is_off_never_silently_ignored(monkeypatch):
    with patch("app.services.speaking_service.create_submission", AsyncMock()) as create:
        r = client(UserRole.STUDENT, monkeypatch).post("/api/v1/speaking/submissions", data={"topic": "t", "model_option_id": "speaking-1p7b"}, files=AUDIO)
    assert r.status_code == 404 and create.await_count == 0


def test_student_submission_without_an_option_still_uses_the_legacy_call(monkeypatch):
    out = SpeakingSubmissionStatusOut(submission_id=uuid.uuid4(), status="processing")
    with patch("app.services.speaking_service.create_submission", AsyncMock(return_value=out)) as create:
        r = client(UserRole.STUDENT, monkeypatch).post("/api/v1/speaking/submissions", data={"topic": "t"}, files=AUDIO)
    assert r.status_code == 201 and create.await_args.kwargs["model_option_id"] is None and "run_kind" not in create.await_args.kwargs


def test_roles_are_enforced_before_any_flag_or_logic(monkeypatch):
    sid = uuid.uuid4()
    assert client(UserRole.STUDENT, monkeypatch, FLAGS).post("/api/v1/teacher/speaking/self-submissions", data={"topic": "t"}, files=AUDIO).status_code == 403
    assert client(UserRole.STUDENT, monkeypatch, FLAGS).post(f"/api/v1/teacher/speaking/submissions/{sid}/rescores", json={}, headers=IDEM).status_code == 403
    assert client(UserRole.TEACHER, monkeypatch, FLAGS).post(f"/api/v1/speaking/submissions/{sid}/shares", json={"teacherId": str(uuid.uuid4())}).status_code == 403
    assert client(UserRole.TEACHER, monkeypatch, FLAGS).get("/api/v1/speaking/shares").status_code == 403
    assert client(UserRole.STUDENT, monkeypatch, FLAGS).get("/api/v1/teacher/speaking/shared-with-me").status_code == 403
    assert client(UserRole.TEACHER, monkeypatch, FLAGS).get(f"/api/v1/speaking/submissions/{sid}/teacher-rescores").status_code == 403
    assert client(None, monkeypatch, FLAGS).get("/api/v1/speaking/ai/models").status_code == 401


def test_rescore_requires_an_idempotency_key_header(monkeypatch):
    r = client(UserRole.TEACHER, monkeypatch, FLAGS).post(f"/api/v1/teacher/speaking/submissions/{uuid.uuid4()}/rescores", json={})
    assert r.status_code == 422


def test_models_endpoint_returns_camel_case_options_with_badge_and_disabled_reason(monkeypatch):
    opts = [
        Option("speaking-8b", "Qwen3:8B", "Khuyến nghị", "Qwen3:8B (Khuyến nghị)", True, None),
        Option("speaking-1p7b", "Qwen3-1.7B", "Đang phát triển", "Qwen3-1.7B (Đang phát triển)", False, "Mô hình chưa được phê duyệt để phục vụ."),
    ]
    with patch("app.services.speaking.ai_scoring_service.list_options", AsyncMock(return_value=opts)):
        r = client(UserRole.TEACHER, monkeypatch, FLAGS).get("/api/v1/speaking/ai/models")
    body = r.json()["options"]
    assert r.status_code == 200 and body[0]["optionId"] == "speaking-8b" and body[0]["label"] == "Qwen3:8B (Khuyến nghị)" and body[0]["selectable"] is True
    assert body[1]["selectable"] is False and body[1]["disabledReason"] and body[1]["badge"] == "Đang phát triển"


def test_teacher_self_submission_rejects_before_storing_audio_on_bad_option_or_exhausted_quota(monkeypatch):
    with patch("app.services.speaking_service.create_submission", AsyncMock()) as create:
        bad = AsyncMock(side_effect=HTTPException(409, {"code": "not_active", "message": "m"}))
        with patch("app.services.speaking.ai_scoring_service.resolve_for_submit", bad):
            r = client(UserRole.TEACHER, monkeypatch, SELF_ON).post("/api/v1/teacher/speaking/self-submissions", data={"topic": "t", "model_option_id": "speaking-1p7b"}, files=AUDIO)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_active"
        with patch("app.services.speaking.ai_scoring_service.resolve_for_submit", AsyncMock()), patch("app.api.v1.speaking_ai.get_ai_quota_usage", AsyncMock(return_value=(50, 50))):
            r = client(UserRole.TEACHER, monkeypatch, SELF_ON).post("/api/v1/teacher/speaking/self-submissions", data={"topic": "t"}, files=AUDIO)
        assert r.status_code == 429 and r.json()["detail"]["code"] == "quota_exhausted"
    assert create.await_count == 0


def test_teacher_self_submission_creates_a_lesson_less_teacher_self_submission(monkeypatch):
    out = SpeakingSubmissionStatusOut(submission_id=uuid.uuid4(), status="processing")
    with patch("app.services.speaking_service.create_submission", AsyncMock(return_value=out)) as create, patch(
        "app.services.speaking.ai_scoring_service.resolve_for_submit", AsyncMock()
    ), patch("app.api.v1.speaking_ai.get_ai_quota_usage", AsyncMock(return_value=(3, 50))):
        r = client(UserRole.TEACHER, monkeypatch, SELF_ON).post("/api/v1/teacher/speaking/self-submissions", data={"topic": "t", "model_option_id": "speaking-8b"}, files=AUDIO)
    kw = create.await_args.kwargs
    assert r.status_code == 201 and (kw["run_kind"], kw["lesson_id"], kw["model_option_id"]) == ("teacher_self", None, "speaking-8b")
