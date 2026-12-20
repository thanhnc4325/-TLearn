"""slide_chunks embedding nullable

Revision ID: a8d137429df3
Revises: 0b5f720db72b
Create Date: 2026-10-17 00:00:00.000000+00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a8d137429df3'
down_revision: Union[str, None] = '0b5f720db72b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # LOCAL-RAG-08C-3: relaxes the NOT NULL constraint on slide_chunks.embedding
    # so a SlideChunk can be created locally (text + chunking only, no
    # embedding provider) before a real vector is attached in a later,
    # separate phase. Does NOT change the vector(1536) type, does NOT touch
    # ix_slide_chunks_embedding_hnsw, and does NOT modify any other column
    # or any existing row -- every existing row already has a non-null
    # vector and trivially satisfies the relaxed constraint. Verified safe
    # in isolation (LOCAL-RAG-08C-2): metadata-only change, HNSW index stays
    # valid, dimension enforcement for non-null vectors is unaffected.
    op.alter_column('slide_chunks', 'embedding', nullable=True)


def downgrade() -> None:
    # Fail-safe by design: never fabricate a placeholder vector, never
    # delete rows, and never silently skip the NULL check. If any row still
    # has embedding IS NULL, restoring NOT NULL is refused with a clear
    # error instead of being attempted blindly (which would raise Postgres's
    # own "contains null values" error anyway, but with a much less
    # actionable message for whoever is running the downgrade).
    connection = op.get_bind()
    null_count = connection.execute(
        sa.text("SELECT count(*) FROM slide_chunks WHERE embedding IS NULL")
    ).scalar_one()
    if null_count:
        raise RuntimeError(
            f"Cannot downgrade: {null_count} slide_chunks row(s) have embedding "
            "IS NULL. Backfill or remove those rows' NULL embeddings before "
            "downgrading this migration. Refusing to fabricate placeholder "
            "vectors or delete rows automatically."
        )
    op.alter_column('slide_chunks', 'embedding', nullable=False)
