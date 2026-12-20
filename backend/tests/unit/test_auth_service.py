"""Unit tests for auth_service — Redis is faked in-memory (no live Redis
needed); JWT encode/decode and password hashing run for real (pure,
deterministic, exactly what should be exercised, not mocked)."""

import builtins  # noqa: F401
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.core.security import create_refresh_token, hash_password
from app.models.enums import AccountStatus, UserRole
from app.models.user import User
from app.schemas.user import RegisterRequest
from app.services import auth_service


class _FakeRedis:
    """In-memory stand-in for redis.asyncio.Redis — enough surface for
    auth_service's get/set/delete usage, with real state continuity."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self._sets: dict[str, set[str]] = {}

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False):
        if nx and key in self._store:
            return None
        self._store[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self._store.get(key)

    async def delete(self, key: str) -> None:
        self._store.pop(key, None)
        self._sets.pop(key, None)

    async def sadd(self, key: str, member: str) -> None:
        self._sets.setdefault(key, set()).add(member)

    async def srem(self, key: str, member: str) -> None:
        self._sets.get(key, set()).discard(member)

    async def smembers(self, key: str) -> "builtins.set[str]":
        return set(self._sets.get(key, set()))

    async def expire(self, key: str, seconds: int) -> None:
        return None


@pytest.fixture(autouse=True)
def _fake_redis_for_module():
    """Every test in this module gets an in-memory Redis; tests that need to
    inspect it patch their own (inner patch wins)."""
    with patch("app.services.auth_service.get_redis", return_value=_FakeRedis()):
        yield


def _mock_db(existing_user: User | None = None, scalar_result: User | None = "__default__"):
    db = MagicMock()
    result = existing_user if scalar_result == "__default__" else scalar_result
    db.scalar = AsyncMock(return_value=result)
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    db.get = AsyncMock(return_value=existing_user)
    db.execute = AsyncMock()   # final security remediation (G-06): account_audit.set_context() sets the audit context with one execute()
    return db


def _make_user(**overrides) -> User:
    defaults = dict(
        id=uuid.uuid4(),
        email="student@example.com",
        hashed_password=hash_password("correct-password"),
        full_name="Student One",
        role=UserRole.STUDENT,
        is_active=True,
        account_status=AccountStatus.ACTIVE,
    )
    defaults.update(overrides)
    return User(**defaults)


# --- register_user -----------------------------------------------------------------


async def test_register_user_creates_new_account() -> None:
    db = _mock_db(scalar_result=None)  # no existing user with this email

    user = await auth_service.register_user(
        db,
        email="new@example.com",
        password="secret123",
        full_name="New User",
        role=UserRole.STUDENT,
        account_status=AccountStatus.PENDING_ACTIVATION,
    )

    assert user.email == "new@example.com"
    assert user.hashed_password != "secret123"  # never stored in plaintext
    assert user.account_status == AccountStatus.PENDING_ACTIVATION
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


async def test_register_user_rejects_duplicate_email() -> None:
    db = _mock_db(scalar_result=_make_user())

    with pytest.raises(HTTPException) as exc_info:
        await auth_service.register_user(
            db,
            email="student@example.com",
            password="x",
            full_name="X",
            role=UserRole.STUDENT,
            account_status=AccountStatus.PENDING_ACTIVATION,
        )

    assert exc_info.value.status_code == 409


# --- RegisterRequest schema -- self-registration role restriction -------------------
# ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md: Student and Teacher may
# self-register; Admin may not -- enforced by a field_validator, not merely
# by omitting an `admin` option from some UI, so it holds even for a raw
# API call.


def test_register_request_accepts_student_role() -> None:
    req = RegisterRequest(
        email="s@example.com", password="x" * 8, fullName="S", role=UserRole.STUDENT
    )
    assert req.role == UserRole.STUDENT


def test_register_request_accepts_teacher_role() -> None:
    req = RegisterRequest(
        email="t@example.com", password="x" * 8, fullName="T", role=UserRole.TEACHER
    )
    assert req.role == UserRole.TEACHER


def test_register_request_defaults_to_student_when_role_omitted() -> None:
    """Backward compatible: any existing caller that never sends `role` at
    all (pre-dating this task) keeps getting a Student account, unchanged."""
    req = RegisterRequest(email="s2@example.com", password="x" * 8, fullName="S2")
    assert req.role == UserRole.STUDENT


def test_register_request_rejects_admin_role() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RegisterRequest(email="a@example.com", password="x" * 8, fullName="A", role=UserRole.ADMIN)


# --- authenticate_user ---------------------------------------------------------------


async def test_authenticate_user_succeeds_with_correct_password() -> None:
    user = _make_user()
    db = _mock_db(scalar_result=user)

    result = await auth_service.authenticate_user(
        db, email="student@example.com", password="correct-password"
    )

    assert result is user


async def test_authenticate_user_rejects_wrong_password() -> None:
    db = _mock_db(scalar_result=_make_user())

    with pytest.raises(HTTPException) as exc_info:
        await auth_service.authenticate_user(db, email="student@example.com", password="wrong")

    assert exc_info.value.status_code == 401


async def test_authenticate_user_rejects_unknown_email() -> None:
    db = _mock_db(scalar_result=None)

    with pytest.raises(HTTPException) as exc_info:
        await auth_service.authenticate_user(db, email="nobody@example.com", password="x")

    assert exc_info.value.status_code == 401


async def test_authenticate_user_rejects_inactive_account() -> None:
    db = _mock_db(scalar_result=_make_user(is_active=False))

    with pytest.raises(HTTPException) as exc_info:
        await auth_service.authenticate_user(
            db, email="student@example.com", password="correct-password"
        )

    assert exc_info.value.status_code == 403


# --- issue_tokens / rotate_refresh_token / revoke_refresh_token -----------------------


async def test_issue_tokens_stores_refresh_jti_in_redis() -> None:
    user = _make_user()
    fake_redis = _FakeRedis()

    with patch("app.services.auth_service.get_redis", return_value=fake_redis):
        access_token, refresh_token = await auth_service.issue_tokens(user)

    assert access_token and refresh_token
    assert len(fake_redis._store) == 1  # one jti stored


async def test_rotate_refresh_token_succeeds_and_rotates_jti() -> None:
    user = _make_user()
    fake_redis = _FakeRedis()
    db = _mock_db(existing_user=user)

    with patch("app.services.auth_service.get_redis", return_value=fake_redis):
        _access, old_refresh = await auth_service.issue_tokens(user)
        assert len(fake_redis._store) == 1

        new_access, new_refresh, returned_user = await auth_service.rotate_refresh_token(
            db, refresh_token=old_refresh
        )

    assert returned_user is user
    assert new_access and new_refresh
    assert new_refresh != old_refresh
    assert len(fake_redis._store) == 1  # old jti deleted, new one stored


async def test_rotate_refresh_token_rejects_garbage_token() -> None:
    db = _mock_db()
    fake_redis = _FakeRedis()

    with patch("app.services.auth_service.get_redis", return_value=fake_redis):
        with pytest.raises(HTTPException) as exc_info:
            await auth_service.rotate_refresh_token(db, refresh_token="not-a-real-token")

    assert exc_info.value.status_code == 401


async def test_rotate_refresh_token_rejects_revoked_token() -> None:
    user = _make_user()
    fake_redis = _FakeRedis()  # never populated -> simulates already-revoked/expired
    db = _mock_db(existing_user=user)

    refresh_token, _jti = create_refresh_token(str(user.id))

    with patch("app.services.auth_service.get_redis", return_value=fake_redis):
        with pytest.raises(HTTPException) as exc_info:
            await auth_service.rotate_refresh_token(db, refresh_token=refresh_token)

    assert exc_info.value.status_code == 401


async def test_rotate_refresh_token_rejects_when_user_no_longer_active() -> None:
    user = _make_user()
    fake_redis = _FakeRedis()
    db = _mock_db(existing_user=_make_user(is_active=False))

    with patch("app.services.auth_service.get_redis", return_value=fake_redis):
        _access, refresh_token = await auth_service.issue_tokens(user)
        with pytest.raises(HTTPException) as exc_info:
            await auth_service.rotate_refresh_token(db, refresh_token=refresh_token)

    assert exc_info.value.status_code == 401


async def test_revoke_refresh_token_deletes_stored_jti() -> None:
    user = _make_user()
    fake_redis = _FakeRedis()

    with patch("app.services.auth_service.get_redis", return_value=fake_redis):
        _access, refresh_token = await auth_service.issue_tokens(user)
        assert len(fake_redis._store) == 1
        await auth_service.revoke_refresh_token(refresh_token)

    assert len(fake_redis._store) == 0


async def test_revoke_refresh_token_is_noop_for_garbage_token() -> None:
    with patch("app.services.auth_service.get_redis", return_value=_FakeRedis()):
        await auth_service.revoke_refresh_token("not-a-real-token")  # must not raise


# --- update_profile / change_password --------------------------------------------------


async def test_update_profile_updates_full_name_and_avatar() -> None:
    user = _make_user()
    db = _mock_db(existing_user=user)

    result = await auth_service.update_profile(
        db, user=user, full_name="New Name", avatar_url="https://example.com/a.png"
    )

    assert result.full_name == "New Name"
    assert result.avatar_url == "https://example.com/a.png"
    db.commit.assert_awaited_once()


async def test_update_profile_leaves_unset_fields_unchanged() -> None:
    user = _make_user(full_name="Original Name")
    db = _mock_db(existing_user=user)

    result = await auth_service.update_profile(db, user=user, full_name=None, avatar_url=None)

    assert result.full_name == "Original Name"


async def test_change_password_succeeds_with_correct_current_password() -> None:
    user = _make_user()
    db = _mock_db(existing_user=user)
    old_hash = user.hashed_password

    await auth_service.change_password(
        db, user=user, current_password="correct-password", new_password="brand-new-pass"
    )

    assert user.hashed_password != old_hash
    db.commit.assert_awaited_once()


async def test_change_password_rejects_wrong_current_password() -> None:
    user = _make_user()
    db = _mock_db(existing_user=user)
    old_hash = user.hashed_password

    with pytest.raises(HTTPException) as exc_info:
        await auth_service.change_password(
            db, user=user, current_password="wrong-password", new_password="brand-new-pass"
        )

    assert exc_info.value.status_code == 400
    assert user.hashed_password == old_hash
    db.commit.assert_not_awaited()


# --- request_password_reset / reset_password ------------------------------------------
# Round 17: the reset link is a random token stored only as SHA-256 in password_reset_tokens (no longer a stateless JWT), single use is one
# atomic UPDATE in the database. These mocked tests cover the service logic; the database guarantees (hash only, single use also under a
# concurrent double redemption, expiry, invalidation by a newer request, append-only audit) run against real PostgreSQL in
# tests/integration/test_r17_pg.py.
import hashlib  # noqa: E402

from app.models.auth_security import AuthSecurityEvent, PasswordResetToken  # noqa: E402
from app.services.mail import MailResult  # noqa: E402


class _CapturingTransport:
    name = "capture"

    def __init__(self) -> None:
        self.sent = []

    async def send(self, message):
        self.sent.append(message)
        return MailResult(sent=True, transport=self.name)


def _added(db, cls):
    return [c.args[0] for c in db.add.call_args_list if isinstance(c.args[0], cls)]


async def test_request_password_reset_for_known_email_stores_only_the_hash_and_mails_the_link() -> None:
    user = _make_user()
    db = _mock_db(scalar_result=user)
    db.execute = AsyncMock()
    transport = _CapturingTransport()
    with patch("app.services.auth_service.get_mail_transport", return_value=transport):
        assert await auth_service.request_password_reset(db, email="student@example.com") is None
    [row] = _added(db, PasswordResetToken)
    [message] = transport.sent
    token = message.text.split("token=")[1].split()[0]
    assert len(token) >= 43 and row.token_hash == hashlib.sha256(token.encode()).hexdigest() and row.user_id == user.id
    assert message.to == user.email and token in message.html
    assert [e.event for e in _added(db, AuthSecurityEvent)] == ["password_reset_requested"]


async def test_request_password_reset_for_unknown_email_creates_nothing_and_sends_nothing() -> None:
    db = _mock_db(scalar_result=None)
    db.execute = AsyncMock()
    transport = _CapturingTransport()
    with patch("app.services.auth_service.get_mail_transport", return_value=transport):
        assert await auth_service.request_password_reset(db, email="nobody@example.com") is None
    assert _added(db, PasswordResetToken) == [] and transport.sent == []
    [event] = _added(db, AuthSecurityEvent)
    assert event.event == "password_reset_requested_unknown_account" and event.user_id is None and event.detail is None


async def test_request_password_reset_when_mail_is_not_sent_is_audited_but_looks_the_same() -> None:
    db = _mock_db(scalar_result=_make_user())
    db.execute = AsyncMock()
    with patch("app.services.auth_service.get_mail_transport") as get:
        get.return_value.send = AsyncMock(side_effect=OSError("disk full"))
        assert await auth_service.request_password_reset(db, email="student@example.com") is None
    assert [e.event for e in _added(db, AuthSecurityEvent)] == ["password_reset_requested", "password_reset_mail_not_sent"]


def _reset_db(user, redeemed_user_id):
    db = _mock_db(existing_user=user)
    db.scalar = AsyncMock(side_effect=[redeemed_user_id, None])   # 1) the atomic UPDATE ... RETURNING user_id  2) the reason lookup
    db.execute = AsyncMock()
    db.rollback = AsyncMock()
    return db


async def test_reset_password_updates_hashed_password() -> None:
    user = _make_user()
    db = _reset_db(user, user.id)
    old_hash = user.hashed_password
    await auth_service.reset_password(db, token="a-synthetic-token-value", new_password="brand-new-pass")
    assert user.hashed_password != old_hash
    db.commit.assert_awaited_once()
    assert [e.event for e in _added(db, AuthSecurityEvent)] == ["password_reset_completed"]


async def test_reset_password_rejects_empty_or_oversized_token_without_touching_the_db() -> None:
    for token in ("", "x" * 257):
        db = _mock_db()
        with pytest.raises(HTTPException) as exc_info:
            await auth_service.reset_password(db, token=token, new_password="brand-new-pass")
        assert exc_info.value.status_code == 400
        db.scalar.assert_not_awaited()


async def test_reset_password_rejects_a_token_that_redeems_nothing() -> None:
    db = _reset_db(None, None)   # unknown / used / expired / invalidated: the UPDATE matched no row
    with pytest.raises(HTTPException) as exc_info:
        await auth_service.reset_password(db, token="not-a-real-token", new_password="brand-new-pass")
    assert exc_info.value.status_code == 400
    db.rollback.assert_awaited_once()
    [event] = _added(db, AuthSecurityEvent)
    assert event.event == "password_reset_rejected" and event.detail == "reason=unknown_token"


# --- Production Round 2: session revocation, single-use reset, timing --------------


async def test_issue_tokens_indexes_session_per_user() -> None:
    user = _make_user()
    fake = _FakeRedis()
    with patch("app.services.auth_service.get_redis", return_value=fake):
        await auth_service.issue_tokens(user)
    assert len(fake._sets[f"user_refresh:{user.id}"]) == 1


async def test_revoke_all_sessions_invalidates_every_refresh_token() -> None:
    user = _make_user()
    fake = _FakeRedis()
    with patch("app.services.auth_service.get_redis", return_value=fake):
        _, r1 = await auth_service.issue_tokens(user)
        _, r2 = await auth_service.issue_tokens(user)
        await auth_service.revoke_all_sessions(str(user.id))
        for token in (r1, r2):
            with pytest.raises(HTTPException) as exc:
                await auth_service.rotate_refresh_token(_mock_db(user), refresh_token=token)
            assert exc.value.status_code == 401


async def test_change_password_revokes_all_sessions() -> None:
    user = _make_user()
    fake = _FakeRedis()
    with patch("app.services.auth_service.get_redis", return_value=fake):
        _, refresh = await auth_service.issue_tokens(user)
        await auth_service.change_password(
            _mock_db(user),
            user=user,
            current_password="correct-password",
            new_password="another-pass1",
        )
        with pytest.raises(HTTPException) as exc:
            await auth_service.rotate_refresh_token(_mock_db(user), refresh_token=refresh)
    assert exc.value.status_code == 401


async def test_reset_password_revokes_all_sessions() -> None:
    user = _make_user()
    fake = _FakeRedis()
    with patch("app.services.auth_service.get_redis", return_value=fake):
        _, refresh = await auth_service.issue_tokens(user)
        await auth_service.reset_password(_reset_db(user, user.id), token="a-synthetic-token-value", new_password="brand-new-pass")
        with pytest.raises(HTTPException):
            await auth_service.rotate_refresh_token(_mock_db(user), refresh_token=refresh)


async def test_reset_token_is_single_use() -> None:
    # The second redemption's UPDATE matches no row (used_at is set) -> 400. The real database behaviour, including two concurrent
    # redemptions, is in tests/integration/test_r17_pg.py.
    user = _make_user()
    await auth_service.reset_password(_reset_db(user, user.id), token="a-synthetic-token-value", new_password="brand-new-pass")
    with pytest.raises(HTTPException) as exc:
        await auth_service.reset_password(_reset_db(None, None), token="a-synthetic-token-value", new_password="other-new-pass")
    assert exc.value.status_code == 400


async def test_rotated_refresh_token_cannot_be_replayed() -> None:
    user = _make_user()
    fake = _FakeRedis()
    with patch("app.services.auth_service.get_redis", return_value=fake):
        _, refresh = await auth_service.issue_tokens(user)
        await auth_service.rotate_refresh_token(_mock_db(user), refresh_token=refresh)
        with pytest.raises(HTTPException) as exc:
            await auth_service.rotate_refresh_token(_mock_db(user), refresh_token=refresh)
    assert exc.value.status_code == 401


async def test_unknown_email_still_verifies_a_hash() -> None:
    with patch("app.services.auth_service.verify_password", return_value=False) as verify:
        with pytest.raises(HTTPException) as exc:
            await auth_service.authenticate_user(
                _mock_db(scalar_result=None), email="nobody@example.com", password="whatever-pw"
            )
    assert exc.value.status_code == 401
    verify.assert_called_once()
