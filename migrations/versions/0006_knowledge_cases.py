# -*- coding: utf-8 -*-
"""
@File    : migrations/versions/0006_knowledge_cases.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : P7c 反馈写回 case memory 迁移：knowledge_cases 表与唯一/状态索引
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_knowledge_cases"
down_revision: str | None = "0005_incident_feedback"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "knowledge_cases",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column(
            "incident_id",
            sa.String(length=36),
            sa.ForeignKey("incidents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("service", sa.String(length=255), nullable=True),
        sa.Column(
            "summary",
            sa.Text(),
            server_default="",
            nullable=False,
        ),
        sa.Column(
            "root_cause",
            sa.Text(),
            server_default="",
            nullable=False,
        ),
        sa.Column(
            "resolution",
            sa.Text(),
            server_default="",
            nullable=False,
        ),
        sa.Column(
            "feedback_rating", sa.String(length=16), nullable=False
        ),
        sa.Column("feedback_comment", sa.Text(), nullable=True),
        sa.Column("actor", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="active",
            nullable=False,
        ),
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
            "incident_id",
            name="uq_knowledge_cases_tenant_incident",
        ),
    )
    op.create_index(
        "ix_knowledge_cases_tenant_status",
        "knowledge_cases",
        ["tenant_id", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_knowledge_cases_tenant_status",
        table_name="knowledge_cases",
    )
    op.drop_table("knowledge_cases")
