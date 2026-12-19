# -*- coding: utf-8 -*-
"""
@File    : migrations/versions/0004_code_embeddings.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P3b 向量检索迁移：pgvector 扩展、code_embeddings 表与 repo_commits.embedded_count
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.types import UserDefinedType

revision: str = "0004_code_embeddings"
down_revision: str | None = "0003_code_intel"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


class VectorColumn(UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **kw: object) -> str:
        return "vector"


def _is_postgres() -> bool:
    return op.get_context().dialect.name == "postgresql"


def upgrade() -> None:
    if _is_postgres():
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.add_column(
        "repo_commits",
        sa.Column(
            "embedded_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    embedding_column = (
        sa.Column("embedding", VectorColumn(), nullable=False)
        if _is_postgres()
        else sa.Column("embedding", sa.Text(), nullable=False)
    )
    op.create_table(
        "code_embeddings",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column(
            "repo_id",
            sa.String(length=36),
            sa.ForeignKey("repos.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column(
            "chunk_id",
            sa.String(length=36),
            sa.ForeignKey("code_chunks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        embedding_column,
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "chunk_id", "model", name="uq_code_embeddings_chunk_model"
        ),
    )
    op.create_index(
        "ix_code_embeddings_lookup",
        "code_embeddings",
        ["tenant_id", "repo_id", "commit"],
    )
    op.create_index(
        "ix_code_embeddings_model",
        "code_embeddings",
        ["tenant_id", "repo_id", "commit", "model"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_code_embeddings_model", table_name="code_embeddings"
    )
    op.drop_index(
        "ix_code_embeddings_lookup", table_name="code_embeddings"
    )
    op.drop_table("code_embeddings")
    op.drop_column("repo_commits", "embedded_count")
