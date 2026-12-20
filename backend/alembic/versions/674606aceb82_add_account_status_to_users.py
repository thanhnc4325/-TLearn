"""add account_status to users

Revision ID: 674606aceb82
Revises: 3cad369bd6b9
Create Date: 2026-11-03 13:38:37.847833+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '674606aceb82'
down_revision: Union[str, None] = '3cad369bd6b9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # NOTE: autogenerate also detected "removed" ix_chunk_embeddings_embedding_hnsw /
    # ix_slide_chunks_embedding_hnsw (pre-existing RAG vector indexes) as drift —
    # deliberately removed from upgrade()/downgrade() here, same as migrations
    # 14070d363a04 and 3cad369bd6b9. Not touched by this migration
    # (2026-11-03, account activation policy).
    #
    # server_default='active' (not just the Python-level `default=` on the
    # model) is required here: this ADD COLUMN NOT NULL runs against a
    # table that already has rows (real users, preserved per this
    # migration's own safety requirement) — Postgres needs a value to
    # backfill them with at ALTER TABLE time, which only server_default
    # provides. Every pre-existing account becomes ACTIVE (never
    # retroactively restricted); self-registration explicitly overrides
    # this to PENDING_ACTIVATION at the application layer, not here.
    account_status_enum = sa.Enum('pending_activation', 'active', name='account_status')
    account_status_enum.create(op.get_bind())
    op.add_column(
        'users',
        sa.Column(
            'account_status',
            account_status_enum,
            nullable=False,
            server_default='active',
        ),
    )
    # Drop the server_default after backfill so future inserts must pass
    # it explicitly (matches the model's Python-level default=ACTIVE for
    # defense-in-depth, but keeps the app layer, not a silent DB default,
    # as the actual source of truth for new rows going forward).
    op.alter_column('users', 'account_status', server_default=None)


def downgrade() -> None:
    op.drop_column('users', 'account_status')
    op.execute('DROP TYPE account_status')
