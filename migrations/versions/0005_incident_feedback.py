# -*- coding: utf-8 -*-
"""
@File    : migrations/versions/0005_incident_feedback.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 反馈闭环迁移：incident_feedback 表与租户/事故、评分索引
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_incident_feedback"
down_revision: str | None = "0004_code_embeddings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "incident_feedback",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column(
            "incident_id",
            sa.String(length=36),
            sa.ForeignKey("incidents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rating", sa.String(length=16), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("actor", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_incident_feedback_tenant_incident",
        "incident_feedback",
        ["tenant_id", "incident_id"],
    )
    op.create_index(
        "ix_incident_feedback_tenant_rating",
        "incident_feedback",
        ["tenant_id", "rating"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_incident_feedback_tenant_rating",
        table_name="incident_feedback",
    )
    op.drop_index(
        "ix_incident_feedback_tenant_incident",
        table_name="incident_feedback",
    )
    op.drop_table("incident_feedback")
