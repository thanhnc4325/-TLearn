"""Startup guard (Day 5M, D4.2): the API and the worker refuse to run with a PostgreSQL superuser database identity outside development.

Why: the application role must be the least-privileged `tl_app`. A superuser connection bypasses every trigger-based protection (session_replication_role),
every GRANT and the append-only evidence rules, so it may only be used on a developer's own machine.

Environment trust: the environment comes ONLY from `Settings.environment` (process environment / the repository .env), never from a request. A superuser is accepted
only when ENVIRONMENT was set EXPLICITLY to exactly a value in TRUSTED_FOR_SUPERUSER. An unset, empty, unknown, mis-spelled or differently-cased value
(staging, uat, production, prod, Development, ...) fails closed. The message names the role, never a connection string or password.
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger("tlearn.startup")

TRUSTED_FOR_SUPERUSER = frozenset({"development", "test"})


class UnsafeDatabaseIdentityError(RuntimeError):
    """Raised at startup; the process must not serve requests."""


def superuser_allowed(environment: str | None, explicit: bool) -> bool:
    """Pure decision: True only for an explicitly configured environment that is EXACTLY one of the listed values (no case folding, no trimming: 'Development',
    'dev', ' development' and 'production' are all refused)."""
    return explicit is True and environment in TRUSTED_FOR_SUPERUSER


TRANSIENT_STARTUP_MARKERS = (
    "the database system is in recovery mode",
    "the database system is starting up",
    "the database system is shutting down",
    "the database system is not yet accepting connections",
    "connection refused",
    "could not connect",
    "name or service not known",
    "temporary failure in name resolution",
    "connection reset",
    "server closed the connection",
)


def is_transient_startup_error(exc: BaseException) -> bool:
    """Pure: True for the connection-level errors a PostgreSQL that is still starting or recovering produces."""
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    msg = f"{type(exc).__name__}: {exc}".lower()
    if "cannotconnectnow" in msg:
        return True
    return any(m in msg for m in TRANSIENT_STARTUP_MARKERS)


async def wait_for_database(engine: AsyncEngine, *, max_wait_seconds: float, component: str = "api", sleep=None) -> None:  # noqa: ANN001
    """Round 16 (R16-D07): wait until PostgreSQL accepts connections before the identity guard runs.

    In Round 15 the API process died at startup with "the database system is in recovery mode" after an unclean stop
    (crash recovery took ~2.5 min on the HDD) and needed a manual `docker restart tlearn-api`. Only connection-level
    errors are retried, with capped exponential backoff, for at most `max_wait_seconds`; anything else (wrong password,
    missing database, the superuser refusal) is raised at once. 0 disables the wait."""
    import asyncio
    import time

    sleep = sleep or asyncio.sleep
    deadline = time.monotonic() + max(0.0, max_wait_seconds)
    delay, attempt = 1.0, 0
    while True:
        attempt += 1
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            if attempt > 1:
                logger.info("%s: database is accepting connections after %d attempts", component, attempt)
            return
        except Exception as exc:  # noqa: BLE001
            if not is_transient_startup_error(exc) or time.monotonic() + delay > deadline:
                raise
            logger.warning("%s: database not ready yet (%s); retrying in %.0f s", component, type(exc).__name__, delay)
            await engine.dispose()
            await sleep(delay)
            delay = min(delay * 2, 15.0)


async def enforce_database_identity(engine: AsyncEngine, *, environment: str | None, explicit: bool, component: str = "api") -> None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT current_user::text AS cu, session_user::text AS su, "
                    "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS cu_super, "
                    "(SELECT rolsuper FROM pg_roles WHERE rolname = session_user) AS su_super"
                )
            )
        ).one()
    if not (row.cu_super or row.su_super):
        logger.info("%s database identity %s is not a superuser (ok)", component, row.cu)
        return
    if superuser_allowed(environment, explicit):
        logger.warning(
            "%s runs with the PostgreSQL superuser identity %s: accepted ONLY because ENVIRONMENT=%s was set explicitly. This is not allowed outside development.",
            component, row.cu, environment,
        )
        return
    shown = environment or "(empty)"
    logger.critical("%s refuses to start: database identity %s is a PostgreSQL superuser and ENVIRONMENT=%s (explicit=%s)", component, row.cu, shown, explicit)
    raise UnsafeDatabaseIdentityError(
        f"{component} refuses to start: the database role '{row.cu}' is a PostgreSQL superuser. Use the least-privileged application role (tl_app). "
        f"A superuser identity is accepted only when ENVIRONMENT is explicitly 'development' or 'test' (current: {shown}, explicit: {explicit})."
    )
