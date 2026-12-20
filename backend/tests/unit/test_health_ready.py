"""Round 3: readiness probe semantics and information hygiene."""

from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import health


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(health.router)
    return TestClient(app)


def _patched(db: bool, redis: bool, ollama: bool):
    async def _db():
        return db

    async def _redis():
        return redis

    async def _ollama():
        return ollama

    return (
        patch.object(health, "_check_db", _db),
        patch.object(health, "_check_redis", _redis),
        patch.object(health, "_check_ollama", _ollama),
    )


def _get(db: bool, redis: bool, ollama: bool):
    a, b, c = _patched(db, redis, ollama)
    with a, b, c:
        return _client().get("/health/ready")


def test_ready_when_db_and_redis_up() -> None:
    r = _get(True, True, True)
    assert r.status_code == 200 and r.json() == {
        "status": "ready", "database": True, "redis": True, "ollama": True,
    }


def test_ollama_down_does_not_make_service_unready() -> None:
    r = _get(True, True, False)
    assert r.status_code == 200 and r.json()["ollama"] is False and r.json()["status"] == "ready"


def test_db_or_redis_down_is_503() -> None:
    assert _get(False, True, True).status_code == 503
    assert _get(True, False, True).status_code == 503
    assert _get(False, False, False).json()["status"] == "not_ready"


def test_response_contains_only_status_and_booleans() -> None:
    body = _get(True, True, True).json()
    assert set(body) == {"status", "database", "redis", "ollama"}
    assert all(isinstance(v, bool) for k, v in body.items() if k != "status")


async def test_checks_swallow_exceptions_into_false() -> None:
    class Boom:
        def connect(self):
            raise RuntimeError("secret-host:5432 password=abc")

    with patch.object(health, "engine", Boom()):
        assert await health._check_db() is False
