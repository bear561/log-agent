# -*- coding: utf-8 -*-
"""
@File    : migrations/versions/0007_log_source_configs.py
@Time    : 2026-12-23
@Author  : Xiong Jie
@Desc    : 管理端日志源配置迁移：log_source_configs 表与租户唯一/启用索引
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_log_source_configs"
down_revision: str | None = "0006_knowledge_cases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "log_source_configs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
        sa.Column("config", JSONType, nullable=False),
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
        sa.UniqueConstraint(
            "tenant_id",
            "name",
            name="uq_log_source_configs_tenant_name",
        ),
    )
    op.create_index(
        "ix_log_source_configs_tenant_enabled",
        "log_source_configs",
        ["tenant_id", "enabled"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_log_source_configs_tenant_enabled",
        table_name="log_source_configs",
    )
    op.drop_table("log_source_configs")
