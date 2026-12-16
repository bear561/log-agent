# -*- coding: utf-8 -*-
"""
@File    : migrations/versions/0003_code_intel.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : P3a 代码情报迁移：服务目录、仓库、提交索引状态、符号与切块
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_code_intel"
down_revision: str | None = "0002_alert_loop"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def _is_postgres() -> bool:
    return op.get_context().dialect.name == "postgresql"


def upgrade() -> None:
    op.create_table(
        "services",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("entry", JSONType, nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("tenant_id", "name", name="uq_services_tenant_name"),
    )
    op.create_index(
        "ix_services_tenant_active", "services", ["tenant_id", "is_active"]
    )

    op.create_table(
        "repos",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("credential_env", sa.String(length=128), nullable=True),
        sa.Column(
            "path_prefix", sa.String(length=512), server_default="", nullable=False
        ),
        sa.Column("default_language", sa.String(length=32), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint(
            "tenant_id", "provider", "name", name="uq_repos_tenant_provider_name"
        ),
    )

    op.create_table(
        "repo_commits",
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
            "status", sa.String(length=16), server_default="pending", nullable=False
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "symbol_count", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("chunk_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "truncated_files", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint(
            "tenant_id", "repo_id", "commit", name="uq_repo_commits_tenant_repo_commit"
        ),
    )
    op.create_index(
        "ix_repo_commits_repo_status", "repo_commits", ["repo_id", "status"]
    )

    op.create_table(
        "code_symbols",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column(
            "repo_id",
            sa.String(length=36),
            sa.ForeignKey("repos.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("language", sa.String(length=32), nullable=False),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("doc", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_code_symbols_lookup",
        "code_symbols",
        ["tenant_id", "repo_id", "commit", "path"],
    )
    op.create_index(
        "ix_code_symbols_symbol",
        "code_symbols",
        ["tenant_id", "repo_id", "commit", "symbol"],
    )

    op.create_table(
        "code_chunks",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column(
            "repo_id",
            sa.String(length=36),
            sa.ForeignKey("repos.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=True),
        sa.Column("language", sa.String(length=32), nullable=False),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("chunk_kind", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_code_chunks_lookup", "code_chunks", ["tenant_id", "repo_id", "commit"]
    )
    op.create_index(
        "ix_code_chunks_path",
        "code_chunks",
        ["tenant_id", "repo_id", "commit", "path"],
    )

    if _is_postgres():
        op.add_column(
            "code_chunks",
            sa.Column(
                "content_tsv",
                postgresql.TSVECTOR(),
                sa.Computed("to_tsvector('simple', content)", persisted=True),
                nullable=True,
            ),
        )
        op.create_index(
            "ix_code_chunks_content_tsv",
            "code_chunks",
            ["content_tsv"],
            postgresql_using="gin",
        )


def downgrade() -> None:
    if _is_postgres():
        op.drop_index("ix_code_chunks_content_tsv", table_name="code_chunks")
        op.drop_column("code_chunks", "content_tsv")
    op.drop_index("ix_code_chunks_path", table_name="code_chunks")
    op.drop_index("ix_code_chunks_lookup", table_name="code_chunks")
    op.drop_table("code_chunks")
    op.drop_index("ix_code_symbols_symbol", table_name="code_symbols")
    op.drop_index("ix_code_symbols_lookup", table_name="code_symbols")
    op.drop_table("code_symbols")
    op.drop_index("ix_repo_commits_repo_status", table_name="repo_commits")
    op.drop_table("repo_commits")
    op.drop_table("repos")
    op.drop_index("ix_services_tenant_active", table_name="services")
    op.drop_table("services")
