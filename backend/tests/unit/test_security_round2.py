"""Production Round 2 -- rate limiting, headers, body limits, validation hardening,
config validation, lesson/support access checks."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core import rate_limit
from app.core.config import Settings
from app.middleware.error_handlers import register_error_handlers
from app.middleware.security import RequestSizeLimitMiddleware, SecurityHeadersMiddleware
from app.models.enums import UserRole
from app.schemas.support import SupportRequestCreate
from app.schemas.user import LoginRequest, RegisterRequest
from app.services import lesson_service


class _CounterRedis:
    def __init__(self) -> None:
        self.n: dict[str, int] = {}

    async def incr(self, key):
        self.n[key] = self.n.get(key, 0) + 1
        return self.n[key]

    async def expire(self, key, s):
        return True

    async def ttl(self, key):
        return 42

    async def delete(self, key):
        self.n.pop(key, None)

    async def eval(self, script, numkeys, key, window):  # R17-A01: the limiter now counts through one atomic script
        return [await self.incr(key), 42]


# --- rate limiter ---------------------------------------------------------------


async def test_rate_limit_blocks_after_limit_with_retry_after() -> None:
    fake = _CounterRedis()
    with patch("app.core.rate_limit.get_redis", return_value=fake):
        for _ in range(3):
            await rate_limit.enforce_rate_limit("t", "a@x.com", limit=3, window_seconds=60)
        with pytest.raises(HTTPException) as exc:
            await rate_limit.enforce_rate_limit("t", "a@x.com", limit=3, window_seconds=60)
    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"] == "42"


async def test_rate_limit_is_per_identifier_and_case_insensitive() -> None:
    fake = _CounterRedis()
    with patch("app.core.rate_limit.get_redis", return_value=fake):
        await rate_limit.enforce_rate_limit("t", "A@x.com", limit=1, window_seconds=60)
        await rate_limit.enforce_rate_limit("t", "b@x.com", limit=1, window_seconds=60)
        with pytest.raises(HTTPException):
            await rate_limit.enforce_rate_limit("t", "a@X.com", limit=1, window_seconds=60)


async def test_rate_limit_keys_do_not_contain_raw_email() -> None:
    fake = _CounterRedis()
    with patch("app.core.rate_limit.get_redis", return_value=fake):
        await rate_limit.enforce_rate_limit("t", "secret@x.com", limit=5, window_seconds=60)
    assert all("secret" not in k for k in fake.n)


async def test_rate_limit_fails_open_on_redis_error() -> None:
    broken = MagicMock()
    broken.eval = AsyncMock(side_effect=ConnectionError("down"))  # R17-A01: the counting call is now eval
    with patch("app.core.rate_limit.get_redis", return_value=broken):
        await rate_limit.enforce_rate_limit("t", "a", limit=1, window_seconds=60)


async def test_clear_rate_limit_resets_counter() -> None:
    fake = _CounterRedis()
    with patch("app.core.rate_limit.get_redis", return_value=fake):
        await rate_limit.enforce_rate_limit("t", "a", limit=1, window_seconds=60)
        await rate_limit.clear_rate_limit("t", "a")
        await rate_limit.enforce_rate_limit("t", "a", limit=1, window_seconds=60)


# --- middleware + error handler (real ASGI app) -----------------------------------


def _app(max_json=100, max_upload=1000) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(
        RequestSizeLimitMiddleware, max_json_bytes=max_json, max_upload_bytes=max_upload
    )
    app.add_middleware(SecurityHeadersMiddleware, enable_hsts=True)

    @app.post("/api/v1/auth/echo")
    async def echo(payload: LoginRequest) -> dict[str, str]:
        return {"ok": "1"}

    @app.post("/raw")
    async def raw(body: dict) -> dict[str, int]:
        return {"n": len(body)}

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"ok": "1"}

    return TestClient(app, raise_server_exceptions=False)


def test_security_headers_present() -> None:
    r = _app().get("/ping")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "strict-transport-security" in r.headers


def test_auth_responses_are_not_cacheable() -> None:
    r = _app(max_json=1000).post(
        "/api/v1/auth/echo", json={"email": "a@example.com", "password": "x"}
    )
    assert r.headers["cache-control"] == "no-store"


def test_oversized_json_body_rejected_with_413() -> None:
    r = _app(max_json=100).post("/raw", json={"a": "x" * 500})
    assert r.status_code == 413
    assert r.json()["code"] == "payload_too_large"


def test_normal_json_body_passes() -> None:
    assert _app(max_json=100).post("/raw", json={"a": 1}).status_code == 200


def test_non_json_body_uses_upload_limit() -> None:
    c = _app(max_json=100, max_upload=1000)
    r = c.post("/raw", content=b"x" * 2000, headers={"content-type": "application/octet-stream"})
    assert r.status_code == 413


def test_validation_error_does_not_echo_submitted_value() -> None:
    r = _app(max_json=1000).post(
        "/api/v1/auth/echo", json={"email": "not-an-email", "password": "Sup3rSecret!"}
    )
    assert r.status_code == 422
    assert "Sup3rSecret!" not in r.text and "not-an-email" not in r.text
    assert set(r.json()["errors"][0]) == {"loc", "msg", "type"}


# --- schemas -----------------------------------------------------------------------


def test_password_length_is_capped() -> None:
    with pytest.raises(ValidationError):
        LoginRequest(email="a@example.com", password="x" * 129)
    with pytest.raises(ValidationError):
        RegisterRequest(email="a@example.com", password="x" * 129, full_name="A")


def test_support_message_is_bounded_and_nonempty() -> None:
    with pytest.raises(ValidationError):
        SupportRequestCreate(message="")
    with pytest.raises(ValidationError):
        SupportRequestCreate(message="x" * 2001)
    SupportRequestCreate(message="ok")


# --- settings -----------------------------------------------------------------------


def test_production_rejects_default_or_short_jwt_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="production", jwt_secret_key="change-me-in-env")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="production", jwt_secret_key="short")


def test_production_accepts_strong_secret_and_dev_allows_default() -> None:
    Settings(_env_file=None, environment="production", jwt_secret_key="x" * 40)
    assert Settings(_env_file=None).is_development


# --- lesson access check ---------------------------------------------------------------


def _user(role=UserRole.STUDENT):
    return MagicMock(id=uuid.uuid4(), role=role)


async def test_unenrolled_student_fails_lesson_id_check() -> None:
    db = MagicMock()
    db.get = AsyncMock(side_effect=[MagicMock(course_id=uuid.uuid4()), MagicMock()])
    db.scalar = AsyncMock(return_value=None)  # no enrollment
    with pytest.raises(HTTPException) as exc:
        await lesson_service.assert_can_view_lesson_id(db, lesson_id=uuid.uuid4(), user=_user())
    assert exc.value.status_code == 403


async def test_enrolled_student_and_teacher_pass_lesson_id_check() -> None:
    db = MagicMock()
    db.get = AsyncMock(side_effect=[MagicMock(course_id=uuid.uuid4()), MagicMock()])
    db.scalar = AsyncMock(return_value=MagicMock())
    await lesson_service.assert_can_view_lesson_id(db, lesson_id=uuid.uuid4(), user=_user())
    db.get = AsyncMock(side_effect=[MagicMock(course_id=uuid.uuid4()), MagicMock()])
    await lesson_service.assert_can_view_lesson_id(
        db, lesson_id=uuid.uuid4(), user=_user(UserRole.TEACHER)
    )


async def test_missing_lesson_is_404() -> None:
    db = MagicMock()
    db.get = AsyncMock(return_value=None)
    with pytest.raises(HTTPException) as exc:
        await lesson_service.assert_can_view_lesson_id(db, lesson_id=uuid.uuid4(), user=_user())
    assert exc.value.status_code == 404
