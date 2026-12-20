"""Unit tests for the a8d137429df3 migration's Python logic (LOCAL-RAG-08C-3).

Fully offline: `alembic.op` is mocked, no real PostgreSQL connection is ever
made, and `alembic upgrade`/`downgrade` are never invoked. These tests only
exercise the migration module's `upgrade()`/`downgrade()` functions
directly, as plain Python, to verify their logic without touching any
database (isolated or production)."""

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "a8d137429df3_slide_chunks_embedding_nullable.py"
)


def _load_migration_module():
    spec = importlib.util.spec_from_file_location(
        "a8d137429df3_slide_chunks_embedding_nullable", _MIGRATION_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


migration = _load_migration_module()


# --- revision metadata ------------------------------------------------------------


def test_revision_and_down_revision() -> None:
    assert migration.revision == "a8d137429df3"
    assert migration.down_revision == "0b5f720db72b"


# --- upgrade(): only the one nullable change, nothing else ----------------------


def test_upgrade_only_alters_embedding_nullable() -> None:
    with patch.object(migration, "op") as mock_op:
        migration.upgrade()

    mock_op.alter_column.assert_called_once_with("slide_chunks", "embedding", nullable=True)
    # no other op.* call of any kind (create_table, drop_column, execute, etc.)
    called_names = {c[0] for c in mock_op.method_calls}
    assert called_names == {"alter_column"}


# --- downgrade(): fail-safe when NULL rows exist ---------------------------------


def test_downgrade_refuses_when_null_rows_exist() -> None:
    fake_connection = MagicMock()
    fake_connection.execute.return_value.scalar_one.return_value = 2

    with patch.object(migration, "op") as mock_op:
        mock_op.get_bind.return_value = fake_connection
        with pytest.raises(RuntimeError, match="2 slide_chunks row"):
            migration.downgrade()

    # must never attempt the NOT NULL restore, never delete, never fabricate
    mock_op.alter_column.assert_not_called()


def test_downgrade_proceeds_when_no_null_rows_exist() -> None:
    fake_connection = MagicMock()
    fake_connection.execute.return_value.scalar_one.return_value = 0

    with patch.object(migration, "op") as mock_op:
        mock_op.get_bind.return_value = fake_connection
        migration.downgrade()

    mock_op.alter_column.assert_called_once_with("slide_chunks", "embedding", nullable=False)


def test_downgrade_never_deletes_or_updates_rows() -> None:
    """The NULL-count check must be a pure SELECT -- never DELETE/UPDATE."""
    fake_connection = MagicMock()
    fake_connection.execute.return_value.scalar_one.return_value = 0

    with patch.object(migration, "op") as mock_op:
        mock_op.get_bind.return_value = fake_connection
        migration.downgrade()

    executed_sql = str(fake_connection.execute.call_args.args[0])
    assert "SELECT" in executed_sql.upper()
    assert "DELETE" not in executed_sql.upper()
    assert "UPDATE" not in executed_sql.upper()
