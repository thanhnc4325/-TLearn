"""Round 17 closure (R17-D07, R17-D08) against REAL infrastructure: scratch PostgreSQL + the scratch Redis, through the real FastAPI
app (app.main) over ASGI. Broken-Redis cases use REAL failing Redis clients (a closed port, a TCP server that never answers, a
wrong password), not mocks. Synthetic users only; skipped unless TLEARN_SCRATCH_DB_TEST=1 on a scratch DB.
Run: cl_cli <scratch_db> d5m_super SUPER_PW python -m pytest tests/integration/test_r17_closure_pg.py"""
import asyncio
import json
import time
import uuid
from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select, text

from app.core import rate_limit
from app.core.config import get_settings
from app.core.security import verify_password
from app.main import app
from app.models.auth_security import AuthSecurityEvent, PasswordResetToken
from app.models.enums import UserRole
from app.services import auth_service

API = "/api/v1/auth"


def _client():
    ip = f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}"
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(ip, 4000)), base_url="http://test", timeout=30)


@pytest.fixture(autouse=True)
async def _app_clients_in_this_loop():
    """The app keeps a module-level Redis client and a global SQLAlchemy engine. pytest-asyncio gives each test its own event loop,
    so connections opened in an earlier test belong to a closed loop. Start every test with a fresh client and pool (test-only)."""
    from app.db import session as app_session
    await app_session.engine.dispose(close=False)
    rate_limit._redis = None
    yield
    if rate_limit._redis is not None:
        await rate_limit._redis.aclose()
        rate_limit._redis = None
    await app_session.engine.dispose()


@pytest.fixture
def outbox(tmp_path, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "mail_transport", "local_outbox")
    monkeypatch.setattr(s, "mail_outbox_dir", str(tmp_path / "outbox"))
    monkeypatch.setattr(s, "password_reset_min_response_ms", 0)
    return tmp_path / "outbox"


@pytest.fixture
async def real_redis():
    r = Redis.from_url(get_settings().redis_connection_url, decode_responses=True)
    assert await r.ping()
    yield r
    await r.aclose()


@pytest.fixture
async def dead_redis():
    """Nothing listens on port 1: every call raises a real ConnectionError."""
    r = Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.5, decode_responses=True)
    yield r
    await r.aclose()


def _outbox_files(outbox):
    return sorted(outbox.glob("*.json")) if outbox.exists() else []


def _token(path):
    return json.loads(path.read_text(encoding="utf-8"))["text"].split("token=")[1].split()[0]


async def _tokens(db, uid):
    return (await db.scalars(select(PasswordResetToken).where(PasswordResetToken.user_id == uid))).all()


async def _events(db, uid):
    return [(e.event, e.detail) for e in (await db.scalars(select(AuthSecurityEvent).where(AuthSecurityEvent.user_id == uid).order_by(AuthSecurityEvent.created_at))).all()]


# ------------------------------------------------------------------------------------------------- 1-2 healthy Redis
async def test_healthy_existing_and_unknown_account_same_response(db, make_user, outbox, real_redis):
    u = await make_user(UserRole.TEACHER)
    async with _client() as c:
        a = await c.post(f"{API}/forgot-password", json={"email": u.email})
        b = await c.post(f"{API}/forgot-password", json={"email": f"nobody-{uuid.uuid4().hex[:8]}@example.com"})
    assert (a.status_code, a.json()) == (b.status_code, b.json()) == (200, {"success": True})
    assert len(await _tokens(db, u.id)) == 1 and len(_outbox_files(outbox)) == 1


# ------------------------------------------------------------------------------------------------- 3-6 Redis failures
async def _broken_client(kind):
    """Real failing Redis clients (built inside the test's own event loop)."""
    if kind == "down":
        return Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.5, decode_responses=True), None
    if kind == "hang":
        async def handler(reader, writer):
            await asyncio.sleep(60)
        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        return Redis(host="127.0.0.1", port=server.sockets[0].getsockname()[1], decode_responses=True), server
    s = get_settings()
    return Redis(host=s.redis_host, port=s.redis_port, password="r17-wrong-password", decode_responses=True), None


@pytest.mark.parametrize("broken", ["down", "hang", "auth"])
async def test_redis_failure_refuses_and_creates_nothing(db, make_user, outbox, broken, monkeypatch):
    monkeypatch.setattr(rate_limit, "RATE_LIMIT_REDIS_TIMEOUT_SECONDS", 0.5)
    client, server = await _broken_client(broken)
    u = await make_user(UserRole.TEACHER)
    tokens_before = await db.scalar(text("select count(*) from password_reset_tokens"))
    events_before = await db.scalar(text("select count(*) from auth_security_events"))
    with patch("app.core.rate_limit.get_redis", return_value=client), patch.object(auth_service, "get_mail_transport") as mail:
        async with _client() as c:
            t0 = time.monotonic()
            r = await c.post(f"{API}/forgot-password", json={"email": u.email})
            elapsed = time.monotonic() - t0
    if server is not None:
        server.close()
    await client.aclose()
    assert r.status_code == 503 and elapsed < 5
    assert await db.scalar(text("select count(*) from password_reset_tokens")) == tokens_before      # no token generated or stored
    assert await db.scalar(text("select count(*) from auth_security_events")) == events_before      # not even an account lookup
    assert _outbox_files(outbox) == []                                                               # no outbox item
    mail.assert_not_called()                                                                         # no provider invocation


# ------------------------------------------------------------------------------------------------- 7 recovery
async def test_recovery_after_an_outage(db, make_user, outbox, dead_redis, real_redis):
    u = await make_user(UserRole.TEACHER)
    async with _client() as c:
        with patch("app.core.rate_limit.get_redis", return_value=dead_redis):
            assert (await c.post(f"{API}/forgot-password", json={"email": u.email})).status_code == 503
        r = await c.post(f"{API}/forgot-password", json={"email": u.email})     # real Redis again
    assert r.status_code == 200 and len(await _tokens(db, u.id)) == 1 and len(_outbox_files(outbox)) == 1


# ------------------------------------------------------------------------------------------------- 8-10 limits, concurrency
async def test_concurrent_requests_for_one_account(db, make_user, outbox, real_redis):
    u = await make_user(UserRole.TEACHER)
    limit = get_settings().auth_forgot_max_per_email
    async with _client() as c:
        rs = await asyncio.gather(*[c.post(f"{API}/forgot-password", json={"email": u.email}) for _ in range(limit * 3)])
    codes = sorted(r.status_code for r in rs)
    assert codes == [200] * limit + [429] * (limit * 2), codes
    rows = await _tokens(db, u.id)
    assert len(rows) == limit and len(_outbox_files(outbox)) == limit
    open_rows = [x for x in rows if x.used_at is None and x.invalidated_at is None]
    assert len(open_rows) == 1, "a new request must invalidate every earlier link, also under concurrency"


async def test_repeated_requests_from_one_client_are_limited(db, outbox, real_redis, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_forgot_max_per_ip", 4)
    async with _client() as c:
        codes = [(await c.post(f"{API}/forgot-password", json={"email": f"n{i}-{uuid.uuid4().hex[:6]}@example.com"})).status_code for i in range(6)]
    assert codes == [200] * 4 + [429, 429]


# ------------------------------------------------------------------------------------------------- 15-19 the full flow after the fix
async def test_full_reset_flow_reuse_expiry_revocation_and_audit(db, make_user, outbox, real_redis):
    u = await make_user(UserRole.TEACHER)
    uid = u.id
    async with _client() as c:
        login = await c.post(f"{API}/login", json={"email": u.email, "password": "pw-scratch-1"})
        assert login.status_code == 200
        old_cookie = login.cookies.get("tlearn_refresh_token")
        assert (await c.post(f"{API}/forgot-password", json={"email": u.email})).status_code == 200
        tok = _token(_outbox_files(outbox)[-1])
        ok = await c.post(f"{API}/reset-password", json={"token": tok, "newPassword": "Scratch-new-pass-1"})
        again = await c.post(f"{API}/reset-password", json={"token": tok, "newPassword": "Scratch-new-pass-2"})
        c.cookies.clear()
        refresh = await c.post(f"{API}/refresh", json={"refreshToken": old_cookie})
        old_login = await c.post(f"{API}/login", json={"email": u.email, "password": "pw-scratch-1"})
        new_login = await c.post(f"{API}/login", json={"email": u.email, "password": "Scratch-new-pass-1"})
    assert ok.status_code == 200 and again.status_code == 400                         # single use
    assert refresh.status_code == 401                                                 # earlier session revoked
    assert old_login.status_code == 401 and new_login.status_code == 200
    # expiry: a fresh link whose expiry is moved into the past is refused
    async with _client() as c:
        assert (await c.post(f"{API}/forgot-password", json={"email": u.email})).status_code == 200
        tok2 = _token(_outbox_files(outbox)[-1])
        await db.execute(text("update password_reset_tokens set created_at = now() - interval '2 hours', expires_at = now() - interval '1 hour' "
                              "where user_id = :u and used_at is null and invalidated_at is null"), {"u": uid})
        await db.commit()
        expired = await c.post(f"{API}/reset-password", json={"token": tok2, "newPassword": "Scratch-new-pass-3"})
    assert expired.status_code == 400
    ev = await _events(db, uid)
    assert [e for e, _ in ev] == ["password_reset_requested", "password_reset_completed", "password_reset_rejected",
                                  "password_reset_requested", "password_reset_rejected"]
    assert [d for e, d in ev if e == "password_reset_rejected"] == ["reason=used", "reason=expired"]


# ------------------------------------------------------------------------------------------------- R17-D08 with real DB
async def test_redis_failure_at_completion_keeps_password_and_link(db, make_user, outbox, real_redis, dead_redis):
    u = await make_user(UserRole.TEACHER)
    uid = u.id
    async with _client() as c:
        assert (await c.post(f"{API}/forgot-password", json={"email": u.email})).status_code == 200
    tok = _token(_outbox_files(outbox)[-1])
    # the rate limit still works (real Redis) but session revocation cannot reach Redis
    with patch("app.services.auth_service.get_redis", return_value=dead_redis):
        async with _client() as c:
            r = await c.post(f"{API}/reset-password", json={"token": tok, "newPassword": "Scratch-new-pass-9"})
    assert r.status_code == 503
    db.expire_all()
    user_pw = await db.scalar(text("select hashed_password from users where id = :u"), {"u": uid})
    assert verify_password("pw-scratch-1", user_pw)                                                  # password unchanged
    row = (await _tokens(db, uid))[-1]
    assert row.used_at is None and row.invalidated_at is None                                        # link not consumed
    assert (await _events(db, uid))[-1] == ("password_reset_rejected", "reason=session_revocation_unavailable")
    async with _client() as c:                                                                       # retry works once Redis is back
        assert (await c.post(f"{API}/reset-password", json={"token": tok, "newPassword": "Scratch-new-pass-9"})).status_code == 200


async def test_reset_completion_refused_when_rate_limit_redis_is_down(db, make_user, outbox, real_redis, dead_redis):
    u = await make_user(UserRole.TEACHER)
    async with _client() as c:
        assert (await c.post(f"{API}/forgot-password", json={"email": u.email})).status_code == 200
    tok = _token(_outbox_files(outbox)[-1])
    with patch("app.core.rate_limit.get_redis", return_value=dead_redis):
        async with _client() as c:
            assert (await c.post(f"{API}/reset-password", json={"token": tok, "newPassword": "Scratch-new-pass-5"})).status_code == 503
    row = (await _tokens(db, u.id))[-1]
    assert row.used_at is None


# ------------------------------------------------------------------------------------------------- 11 timing
async def test_timing_floor_known_vs_unknown(db, make_user, outbox, real_redis, monkeypatch):
    monkeypatch.setattr(get_settings(), "password_reset_min_response_ms", 400)
    monkeypatch.setattr(get_settings(), "auth_forgot_max_per_email", 50)
    u = await make_user(UserRole.TEACHER)
    known, unknown = [], []
    async with _client() as c:
        for i in range(6):
            for email, bucket in ((u.email, known), (f"nobody-{uuid.uuid4().hex[:8]}@example.com", unknown)):
                t0 = time.monotonic()
                assert (await c.post(f"{API}/forgot-password", json={"email": email})).status_code == 200
                bucket.append(time.monotonic() - t0)
    med = lambda xs: sorted(xs)[len(xs) // 2]  # noqa: E731
    assert min(known + unknown) >= 0.39
    assert abs(med(known) - med(unknown)) < 0.1, (known, unknown)
