"""Round 16 regression tests (unit, no database):

R16-D04  an unhandled exception still returns the JSON 500 WITH CORS headers (the browser used to report a CORS error).
R16-D07  startup waits (bounded) for a PostgreSQL that is starting/recovering; other errors are raised at once.
"""
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.db import superuser_guard as g
from app.main import app


# ---------------------------------------------------------------- R16-D04
def test_unhandled_exception_returns_json_500_with_cors_headers():
    origin = get_settings().cors_origin_list[0]

    async def boom():
        raise RuntimeError("synthetic failure for the R16-D04 test")

    app.router.add_api_route("/__r16_boom", boom, methods=["GET"])
    try:
        r = TestClient(app, raise_server_exceptions=False).get("/__r16_boom", headers={"Origin": origin})
    finally:
        app.router.routes[:] = [rt for rt in app.router.routes if getattr(rt, "path", None) != "/__r16_boom"]
    assert r.status_code == 500
    assert r.json() == {"message": "Đã có lỗi xảy ra ở máy chủ.", "code": "internal_error"}
    assert r.headers.get("access-control-allow-origin") == origin
    assert "synthetic failure" not in r.text  # no internal detail leaks


def test_http_errors_are_unchanged_by_the_middleware():
    r = TestClient(app).get("/api/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["code"] == "http_error"


# ---------------------------------------------------------------- R16-D07
@pytest.mark.parametrize(
    "exc",
    [
        ConnectionRefusedError("connect call failed"),
        OSError("Connection refused"),
        Exception("asyncpg.exceptions.CannotConnectNowError: the database system is in recovery mode"),
        Exception("the database system is starting up"),
    ],
)
def test_transient_startup_errors_are_recognised(exc):
    assert g.is_transient_startup_error(exc)


@pytest.mark.parametrize(
    "exc",
    [
        Exception('password authentication failed for user "tl_app"'),
        Exception('database "tlearn" does not exist'),
        g.UnsafeDatabaseIdentityError("superuser"),
        ValueError("bad config"),
    ],
)
def test_permanent_errors_are_not_retried(exc):
    assert not g.is_transient_startup_error(exc)


class _Conn:
    def __init__(self, outcome):
        self.outcome = outcome

    async def __aenter__(self):
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, *_a, **_k):
        return None


class _Engine:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.connects = 0
        self.disposed = 0

    def connect(self):
        self.connects += 1
        return _Conn(self.outcomes.pop(0) if self.outcomes else None)

    async def dispose(self):
        self.disposed += 1


async def _no_sleep(_s):
    return None


async def test_wait_for_database_retries_while_recovering_then_succeeds():
    rec = Exception("the database system is in recovery mode")
    e = _Engine([rec, rec, rec, None])
    await g.wait_for_database(e, max_wait_seconds=300, sleep=_no_sleep)
    assert e.connects == 4 and e.disposed == 3


async def test_wait_for_database_raises_a_permanent_error_immediately():
    e = _Engine([Exception('password authentication failed for user "tl_app"')])
    with pytest.raises(Exception, match="password authentication failed"):
        await g.wait_for_database(e, max_wait_seconds=300, sleep=_no_sleep)
    assert e.connects == 1


async def test_wait_for_database_gives_up_after_the_deadline():
    e = _Engine([ConnectionRefusedError("refused")] * 5)
    with pytest.raises(ConnectionRefusedError):
        await g.wait_for_database(e, max_wait_seconds=0, sleep=_no_sleep)
    assert e.connects == 1
