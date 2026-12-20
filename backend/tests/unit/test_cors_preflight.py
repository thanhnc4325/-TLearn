"""Browser preflight for the teacher re-score call: the custom Idempotency-Key header must be allowed (found by the real-browser UAT; API-only tests never send a preflight)."""
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app


def test_preflight_allows_the_idempotency_key_header_for_a_configured_origin():
    origin = get_settings().cors_origin_list[0]
    r = TestClient(app).options("/api/v1/teacher/speaking/submissions/x/rescores", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "idempotency-key,content-type,authorization"})
    assert r.status_code == 200, r.text
    assert "idempotency-key" in r.headers["access-control-allow-headers"].lower()


def test_preflight_from_an_unknown_origin_is_refused():
    r = TestClient(app).options("/api/v1/auth/login", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in r.headers
