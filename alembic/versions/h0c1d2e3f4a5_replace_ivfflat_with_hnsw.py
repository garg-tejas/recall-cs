"""replace the IVFFlat embedding index with HNSW

IVFFlat picks its cluster centres when the index is created. f8a9b0c1d2e3 creates it
on an empty table, so every vector inserted afterwards is filed under meaningless
centres and searches miss most true neighbours. HNSW builds incrementally and needs
no training data, so it is correct whether it is created before or after the vectors.

Revision ID: h0c1d2e3f4a5
Revises: g9b0c1d2e3f4
Create Date: 2026-12-24 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op

revision: str = "h0c1d2e3f4a5"
down_revision: Union[str, Sequence[str], None] = "g9b0c1d2e3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "ix_document_chunks_embedding_vector"


def upgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {INDEX}")
    op.execute(
        f"CREATE INDEX {INDEX} ON document_chunks USING hnsw (embedding_vector vector_cosine_ops)"
    )


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {INDEX}")
    op.execute(
        f"CREATE INDEX {INDEX} ON document_chunks "
        "USING ivfflat (embedding_vector vector_cosine_ops) WITH (lists = 100)"
    )
