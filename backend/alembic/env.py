import asyncio
import os
import re
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.core.config import get_settings
from app.db.base import target_metadata

config = context.config
settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.sqlalchemy_database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

metadata = target_metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


_LOCK_TIMEOUT_RE = re.compile(r"[1-9][0-9]{0,5}(ms|s|min)")


def _apply_lock_timeout(connection: Connection) -> None:
    """CR-20: OPT-IN lock wait limit for THIS migration run only.

    Set the OS environment variable MIGRATION_LOCK_TIMEOUT (e.g. `5s`, `3000ms`, `1min`; a unit is
    required, 0/unitless values are refused) when running `alembic upgrade`. It is applied with
    `SET LOCAL` inside the migration transaction, so it ends with that transaction and never changes
    the database, a role or any session setting. If a lock cannot be acquired in time the statement
    fails and PostgreSQL rolls back the WHOLE transaction (every revision of the run). Unset = the
    previous behaviour (wait indefinitely)."""
    raw = os.environ.get("MIGRATION_LOCK_TIMEOUT", "").strip()
    if not raw:
        return
    if not _LOCK_TIMEOUT_RE.fullmatch(raw):
        raise RuntimeError("MIGRATION_LOCK_TIMEOUT must look like 5s, 3000ms or 1min (positive, with a unit)")
    connection.execute(text(f"SET LOCAL lock_timeout = '{raw}'"))
    effective = connection.execute(text("SHOW lock_timeout")).scalar()
    print(f"[migration] lock_timeout for this transaction = {effective}", flush=True)


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        _apply_lock_timeout(connection)
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
