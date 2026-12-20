"""Day 5M (D4.2): the API / worker startup guard against a PostgreSQL superuser database identity outside development. No database needed (fake engine);
the same guard against a real PostgreSQL role is exercised by tests/integration/test_day5m_privileges_pg.py."""
import logging
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.db.superuser_guard import TRUSTED_FOR_SUPERUSER, UnsafeDatabaseIdentityError, enforce_database_identity, superuser_allowed


class _Result:
    def __init__(self, row):
        self._row = row

    def one(self):
        return self._row


class _Conn:
    def __init__(self, row):
        self._row = row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, *_a, **_k):
        return _Result(self._row)


class FakeEngine:
    def __init__(self, *, role="tl_app", cu_super=False, su_super=False):
        self._row = SimpleNamespace(cu=role, su=role, cu_super=cu_super, su_super=su_super)

    def connect(self):
        return _Conn(self._row)


def test_trusted_set_is_exactly_development_and_test():
    assert TRUSTED_FOR_SUPERUSER == frozenset({"development", "test"})


@pytest.mark.parametrize("env,explicit,expected", [
    ("development", True, True), ("test", True, True),
    ("staging", True, False), ("uat", True, False), ("production", True, False), ("prod", True, False),
    ("Development", True, False), (" development", True, False), ("development ", True, False), ("TEST", True, False), ("", True, False), (None, True, False),
    ("development", False, False), ("test", False, False),  # defaulted, not configured => fail closed
])
def test_decision_matrix(env, explicit, expected):
    assert superuser_allowed(env, explicit) is expected


@pytest.mark.parametrize("env", ["staging", "uat", "production", "prod", "", None, "Development"])
async def test_superuser_is_refused_outside_development(env):
    with pytest.raises(UnsafeDatabaseIdentityError) as exc:
        await enforce_database_identity(FakeEngine(role="tlearn", cu_super=True), environment=env, explicit=True, component="api")
    msg = str(exc.value)
    assert "tlearn" in msg and "superuser" in msg and "postgresql" not in msg.lower().replace("a postgresql superuser", "") and "password" not in msg.lower()


async def test_superuser_refused_when_environment_not_explicit_even_if_value_is_development():
    with pytest.raises(UnsafeDatabaseIdentityError):
        await enforce_database_identity(FakeEngine(role="tlearn", cu_super=True), environment="development", explicit=False)


@pytest.mark.parametrize("env", ["development", "test"])
async def test_superuser_is_accepted_in_trusted_environments_with_a_warning(env, caplog):
    with caplog.at_level(logging.WARNING, logger="tlearn.startup"):
        await enforce_database_identity(FakeEngine(role="tlearn", cu_super=True), environment=env, explicit=True, component="worker")
    assert any("superuser identity" in r.getMessage() and "worker" in r.getMessage() for r in caplog.records)


async def test_session_user_superuser_is_also_refused():
    # a superuser session that SET ROLEd to an ordinary role must not pass either
    with pytest.raises(UnsafeDatabaseIdentityError):
        await enforce_database_identity(FakeEngine(role="tl_app", cu_super=False, su_super=True), environment="production", explicit=True)


@pytest.mark.parametrize("env", ["development", "staging", "uat", "production", "", None])
async def test_least_privileged_role_starts_in_every_environment(env):
    await enforce_database_identity(FakeEngine(role="tl_app"), environment=env, explicit=True)
    await enforce_database_identity(FakeEngine(role="tl_app"), environment=env, explicit=False)


def test_settings_reports_whether_environment_was_configured(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert Settings(_env_file=None, jwt_secret_key="x" * 40).environment_is_explicit is False
    assert Settings(_env_file=None, jwt_secret_key="x" * 40).environment == "development"  # historical default, which is why it is not trusted
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert Settings(_env_file=None, jwt_secret_key="x" * 40).environment_is_explicit is True
    monkeypatch.setenv("ENVIRONMENT", "production")
    s = Settings(_env_file=None, jwt_secret_key="x" * 40)
    assert s.environment_is_explicit is True and not superuser_allowed(s.environment, s.environment_is_explicit)


def test_the_guard_reads_no_environment_itself():
    import inspect

    import app.db.superuser_guard as g

    src = inspect.getsource(g)
    assert "os.environ" not in src and "getenv" not in src  # only the Settings values injected by the caller decide; there is no request input
