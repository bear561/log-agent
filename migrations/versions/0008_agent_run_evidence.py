# -*- coding: utf-8 -*-
"""
@File    : migrations/versions/0008_agent_run_evidence.py
@Time    : 2026-12-23
@Author  : Xiong Jie
@Desc    : agent_runs 迁移：新增 evidence JSON 列保存对话排查引用证据详情
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_agent_run_evidence"
down_revision: str | None = "0007_log_source_configs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column(
        "agent_runs",
        sa.Column("evidence", JSONType, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("agent_runs", "evidence")
