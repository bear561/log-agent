# -*- coding: utf-8 -*-
"""
@File    : migrations/versions/0002_alert_loop.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : P2 告警闭环迁移：事故去重字段、告警事件与通知投递
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_alert_loop"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "incidents",
        sa.Column(
            "occurrence_count",
            sa.Integer(),
            server_default="1",
            nullable=False,
        ),
    )
    op.add_column(
        "incidents",
        sa.Column(
            "storm_count", sa.Integer(), server_default="1", nullable=False
        ),
    )
    op.add_column(
        "incidents",
        sa.Column(
            "storm_window_start",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.add_column(
        "incidents",
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.add_column("incidents", sa.Column("alert_name", sa.String(length=255)))
    op.add_column("incidents", sa.Column("source", sa.String(length=64)))
    op.add_column(
        "incidents",
        sa.Column(
            "labels", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )
    op.add_column(
        "incidents",
        sa.Column(
            "annotations", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )
    op.add_column(
        "incidents",
        sa.Column(
            "raw_alert", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )
    op.add_column(
        "incidents",
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "incidents",
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "incidents",
        sa.Column("storm_notified_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "alert_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("incident_id", sa.String(length=36), nullable=False),
        sa.Column("source_event_key", sa.String(length=128), nullable=True),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column(
            "payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"], ["incidents.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_alert_events_tenant_idempotency",
        ),
    )
    op.create_index(
        "ix_alert_events_tenant_received",
        "alert_events",
        ["tenant_id", "received_at"],
    )
    op.create_index(
        "ix_alert_events_incident", "alert_events", ["incident_id"]
    )

    op.create_table(
        "notification_deliveries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("incident_id", sa.String(length=36), nullable=False),
        sa.Column("channel", sa.String(length=64), nullable=False),
        sa.Column("event", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["incident_id"], ["incidents.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_notification_deliveries_tenant_idempotency",
        ),
    )
    op.create_index(
        "ix_notification_deliveries_status_next",
        "notification_deliveries",
        ["status", "next_attempt_at"],
    )
    op.create_index(
        "ix_notification_deliveries_incident",
        "notification_deliveries",
        ["incident_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_notification_deliveries_incident",
        table_name="notification_deliveries",
    )
    op.drop_index(
        "ix_notification_deliveries_status_next",
        table_name="notification_deliveries",
    )
    op.drop_table("notification_deliveries")
    op.drop_index("ix_alert_events_incident", table_name="alert_events")
    op.drop_index(
        "ix_alert_events_tenant_received", table_name="alert_events"
    )
    op.drop_table("alert_events")

    op.drop_column("incidents", "storm_notified_at")
    op.drop_column("incidents", "closed_at")
    op.drop_column("incidents", "acknowledged_at")
    op.drop_column("incidents", "raw_alert")
    op.drop_column("incidents", "annotations")
    op.drop_column("incidents", "labels")
    op.drop_column("incidents", "source")
    op.drop_column("incidents", "alert_name")
    op.drop_column("incidents", "last_seen_at")
    op.drop_column("incidents", "storm_window_start")
    op.drop_column("incidents", "storm_count")
    op.drop_column("incidents", "occurrence_count")