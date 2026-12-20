"""Round 17 closure, R17-D07 (and the related R17-D08 / R17-D01 changes): password-reset initiation and completion FAIL CLOSED when
the rate limit cannot be enforced, sessions are revoked before a password change is committed, and forgot-password has a response-time
floor. Unit level: the real FastAPI app (app.main) through ASGI, with the account/token service replaced by spies, so no database is used.
The real-PostgreSQL + real-Redis versions of these checks are in tests/integration/test_r17_closure_pg.py."""
import asyncio
import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException
from redis.exceptions import AuthenticationError, ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError

from app.core import rate_limit
from app.core.config import get_settings
from app.main import app
from app.services import auth_service

GENERIC_503 = "Chức năng này tạm thời không khả dụng. Vui lòng thử lại sau ít phút."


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

    async def eval(self, script, numkeys, key, window):  # R17-A01: the limiter now counts through one atomic script
        return [await self.incr(key), 42]


class _Broken:
    def __init__(self, exc=None, value=None, hang=False):
        self.exc, self.value, self.hang = exc, value, hang

    async def incr(self, key):
        if self.hang:
            await asyncio.sleep(30)
        if self.exc:
            raise self.exc
        return self.value

    async def expire(self, key, s):
        return True

    async def ttl(self, key):
        return 10

    async def eval(self, script, numkeys, key, window):  # R17-A01: same failure modes, now on the atomic script call
        return [await self.incr(key), 10]


@pytest.fixture
def client():
    transport = httpx.ASGITransport(app=app, client=(f"10.{uuid.uuid4().int % 250}.0.{uuid.uuid4().int % 250}", 4000))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
def spies(monkeypatch):
    """The account work behind the rate limit. Must NOT be reached when the limit cannot be enforced."""
    req, reset, mail = AsyncMock(return_value=None), AsyncMock(return_value=None), MagicMock()
    monkeypatch.setattr(auth_service, "request_password_reset", req)
    monkeypatch.setattr(auth_service, "reset_password", reset)
    monkeypatch.setattr(auth_service, "get_mail_transport", mail)
    monkeypatch.setattr(get_settings(), "password_reset_min_response_ms", 0)
    return req, reset, mail


async def _forgot(client, email="someone@example.com"):
    return await client.post("/api/v1/auth/forgot-password", json={"email": email})


# --------------------------------------------------------------------------------------- forgot-password: Redis broken
@pytest.mark.parametrize("broken", [
    _Broken(exc=RedisConnectionError("connection refused")),                 # Redis down
    _Broken(exc=RedisTimeoutError("timeout")),                               # Redis client timeout
    _Broken(exc=AuthenticationError("invalid password")),                   # Redis auth error
    _Broken(exc=OSError("network unreachable")),                            # socket error
    _Broken(value=None), _Broken(value="7"), _Broken(value=0), _Broken(value=-3), _Broken(value=True),   # invalid / uncertain counters
], ids=["down", "timeout", "auth", "oserror", "none", "string", "zero", "negative", "bool"])
async def test_forgot_password_fails_closed_and_does_no_account_work(client, spies, broken):
    req, _, mail = spies
    with patch("app.core.rate_limit.get_redis", return_value=broken):
        r = await _forgot(client)
    assert r.status_code == 503
    assert r.json()["message"] == GENERIC_503 and r.headers["retry-after"] == "60"
    req.assert_not_awaited()          # no account lookup, no token generated or stored, no outbox item
    mail.assert_not_called()          # no mail transport/provider invoked


async def test_hanging_redis_is_bounded_and_refused(client, spies, monkeypatch):
    monkeypatch.setattr(rate_limit, "RATE_LIMIT_REDIS_TIMEOUT_SECONDS", 0.2)
    t0 = time.monotonic()
    with patch("app.core.rate_limit.get_redis", return_value=_Broken(hang=True)):
        r = await _forgot(client)
    assert r.status_code == 503 and time.monotonic() - t0 < 3
    spies[0].assert_not_awaited()


async def test_the_503_is_identical_for_an_existing_and_an_unknown_address(client, spies):
    with patch("app.core.rate_limit.get_redis", return_value=_Broken(exc=RedisConnectionError("down"))):
        a = await _forgot(client, "r16.student@example.com")
        b = await _forgot(client, f"nobody-{uuid.uuid4().hex[:6]}@example.com")
    assert (a.status_code, a.json(), a.headers["retry-after"]) == (b.status_code, b.json(), b.headers["retry-after"])


async def test_the_refusal_is_logged_without_identifier(client, spies, caplog):
    with patch("app.core.rate_limit.get_redis", return_value=_Broken(exc=RedisConnectionError("down"))):
        await _forgot(client, "private.person@example.com")
    logs = " ".join(r.getMessage() for r in caplog.records if r.name == "tlearn.rate_limit")
    assert "REFUSED (fail closed)" in logs and "forgot:ip" in logs
    assert "private.person" not in logs and "10." not in logs


# --------------------------------------------------------------------------------------- forgot-password: Redis healthy
async def test_healthy_redis_reaches_the_account_work_once_and_answers_generically(client, spies):
    req, _, _ = spies
    with patch("app.core.rate_limit.get_redis", return_value=_CounterRedis()):
        r = await _forgot(client)
    assert r.status_code == 200 and r.json() == {"success": True}
    req.assert_awaited_once()


async def test_recovery_after_an_outage(client, spies):
    req, _, _ = spies
    with patch("app.core.rate_limit.get_redis", return_value=_Broken(exc=RedisConnectionError("down"))):
        assert (await _forgot(client)).status_code == 503
    with patch("app.core.rate_limit.get_redis", return_value=_CounterRedis()):
        assert (await _forgot(client)).status_code == 200
    assert req.await_count == 1


async def test_repeated_requests_for_one_account_hit_the_per_email_limit(client, spies):
    fake = _CounterRedis()
    limit = get_settings().auth_forgot_max_per_email
    with patch("app.core.rate_limit.get_redis", return_value=fake):
        codes = [(await _forgot(client, "same@example.com")).status_code for _ in range(limit + 2)]
    assert codes == [200] * limit + [429, 429]
    assert spies[0].await_count == limit


async def test_repeated_requests_from_one_client_hit_the_per_ip_limit(client, spies):
    fake = _CounterRedis()
    limit = get_settings().auth_forgot_max_per_ip
    with patch("app.core.rate_limit.get_redis", return_value=fake):
        codes = [(await _forgot(client, f"u{i}@example.com")).status_code for i in range(limit + 1)]
    assert codes[:limit] == [200] * limit and codes[-1] == 429


async def test_concurrent_requests_never_exceed_the_limit(client, spies):
    fake = _CounterRedis()
    limit = get_settings().auth_forgot_max_per_email
    with patch("app.core.rate_limit.get_redis", return_value=fake):
        rs = await asyncio.gather(*[_forgot(client, "burst@example.com") for _ in range(limit * 3)])
    assert sorted(r.status_code for r in rs) == [200] * limit + [429] * (limit * 2)
    assert spies[0].await_count == limit


# --------------------------------------------------------------------------------------- response-time floor (R17-D01)
async def test_response_time_floor_applies_to_both_outcomes(client, spies, monkeypatch):
    monkeypatch.setattr(get_settings(), "password_reset_min_response_ms", 300)
    with patch("app.core.rate_limit.get_redis", return_value=_CounterRedis()):
        times = []
        for email in ("a@example.com", "b@example.com"):
            t0 = time.monotonic()
            assert (await _forgot(client, email)).status_code == 200
            times.append(time.monotonic() - t0)
    assert all(t >= 0.29 for t in times)


def test_response_floor_setting_is_bounded():
    from pydantic import ValidationError
    from app.core.config import Settings
    with pytest.raises(ValidationError):
        Settings(password_reset_min_response_ms=6000)
    with pytest.raises(ValidationError):
        Settings(password_reset_min_response_ms=-1)


# --------------------------------------------------------------------------------------- reset completion
async def test_reset_completion_fails_closed_before_touching_the_token(client, spies):
    _, reset, _ = spies
    with patch("app.core.rate_limit.get_redis", return_value=_Broken(exc=RedisConnectionError("down"))):
        r = await client.post("/api/v1/auth/reset-password", json={"token": "x" * 43, "newPassword": "Scratch-pass-123"})
    assert r.status_code == 503
    reset.assert_not_awaited()


# --------------------------------------------------------------------------------------- R17-D08: revoke before commit
class _Db:
    def __init__(self, user_id=None):
        self.added, self.commits, self.rollbacks = [], 0, 0
        self._uid = user_id

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def scalar(self, stmt):
        return self._uid

    async def get(self, model, uid):
        u = MagicMock()
        u.id, u.hashed_password = uid, "old-hash"
        return u

    async def execute(self, stmt, params=None):   # params: final security remediation (G-06), account_audit.set_context()
        return None


async def test_reset_is_rolled_back_when_sessions_cannot_be_revoked(monkeypatch):
    uid = uuid.uuid4()
    db = _Db(user_id=uid)
    monkeypatch.setattr(auth_service, "revoke_all_sessions", AsyncMock(side_effect=RedisConnectionError("down")))
    with pytest.raises(HTTPException) as e:
        await auth_service.reset_password(db, token="t" * 43, new_password="Scratch-pass-123")
    assert e.value.status_code == 503
    assert db.rollbacks == 1
    # exactly one commit: the audit row written AFTER the rollback; the password change itself was never committed
    assert db.commits == 1
    audits = [a for a in db.added if type(a).__name__ == "AuthSecurityEvent"]
    assert [(a.event, a.detail) for a in audits][-1] == ("password_reset_rejected", "reason=session_revocation_unavailable")


async def test_reset_revocation_hang_is_bounded(monkeypatch):
    async def hang(_uid):
        await asyncio.sleep(30)
    monkeypatch.setattr(auth_service, "SESSION_REVOCATION_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(auth_service, "revoke_all_sessions", hang)
    db = _Db(user_id=uuid.uuid4())
    t0 = time.monotonic()
    with pytest.raises(HTTPException) as e:
        await auth_service.reset_password(db, token="t" * 43, new_password="Scratch-pass-123")
    assert e.value.status_code == 503 and time.monotonic() - t0 < 3 and db.rollbacks == 1


async def test_successful_reset_revokes_before_commit(monkeypatch):
    order = []
    db = _Db(user_id=uuid.uuid4())
    orig_commit = db.commit

    async def commit():
        order.append("commit")
        await orig_commit()
    db.commit = commit
    monkeypatch.setattr(auth_service, "revoke_all_sessions", AsyncMock(side_effect=lambda uid: order.append("revoke")))
    await auth_service.reset_password(db, token="t" * 43, new_password="Scratch-pass-123")
    assert order == ["revoke", "commit"]


async def test_change_password_is_not_committed_when_sessions_cannot_be_revoked(monkeypatch):
    db = _Db()
    user = MagicMock()
    user.id = uuid.uuid4()
    monkeypatch.setattr(auth_service, "verify_password", lambda a, b: True)
    monkeypatch.setattr(auth_service, "revoke_all_sessions", AsyncMock(side_effect=RedisConnectionError("down")))
    with pytest.raises(HTTPException) as e:
        await auth_service.change_password(db, user=user, current_password="old", new_password="Scratch-pass-123")
    assert e.value.status_code == 503 and db.commits == 0 and db.rollbacks == 1


# --------------------------------------------------------------------------------------- unchanged default for other buckets
async def test_other_buckets_keep_the_documented_fail_open_default():
    with patch("app.core.rate_limit.get_redis", return_value=_Broken(exc=RedisConnectionError("down"))):
        await rate_limit.enforce_rate_limit("login:email", "a@example.com", limit=1, window_seconds=60)   # no exception
