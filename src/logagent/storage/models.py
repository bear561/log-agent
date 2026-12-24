# -*- coding: utf-8 -*-
"""
@File    : src/logagent/storage/models.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : SQLAlchemy ORM 模型：租户、事故、证据、Agent 运行、审计等
"""

from __future__ import annotations

import json
from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    cast,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator, UserDefinedType

from logagent.utils.time import utcnow

JSONType = JSON().with_variant(JSONB, "postgresql")


class _PgVector(UserDefinedType):
    """Postgres pgvector 列类型：写入时显式 CAST 为 vector。"""

    cache_ok = True

    def get_col_spec(self, **kw: object) -> str:
        return "vector"

    def bind_expression(self, bindvalue):
        return cast(bindvalue, self)


class VectorType(TypeDecorator):
    """跨方言向量列：Postgres 使用 pgvector ``vector``，其他方言以 JSON 文本存储。"""

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(_PgVector())
        return dialect.type_descriptor(Text())

    def process_bind_param(self, value: list[float] | None, dialect):
        """写入向量：Postgres 转 pgvector 字面量，其余方言存 JSON 数组文本。"""
        if value is None:
            return None
        if dialect.name == "postgresql":
            return "[" + ",".join(f"{float(item):.9g}" for item in value) + "]"
        return json.dumps([float(item) for item in value])

    def process_result_value(self, value: object, dialect):
        """从数据库读回向量并解析为 float 列表，兼容 pgvector/JSON 文本格式。"""
        del dialect
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            return [float(item) for item in value]
        if isinstance(value, (bytes, bytearray)):
            raw = value.decode("utf-8").strip()
        else:
            raw = str(value).strip()
        if raw.startswith("["):
            raw = raw[1:]
        if raw.endswith("]"):
            raw = raw[:-1]
        if not raw:
            return []
        return [float(item) for item in raw.split(",")]


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class Incident(Base, TimestampMixin):
    __tablename__ = "incidents"
    __table_args__ = (
        Index("ix_incidents_tenant_fingerprint", "tenant_id", "fingerprint"),
        Index("ix_incidents_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    service: Mapped[str | None] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="open", nullable=False)
    severity: Mapped[str] = mapped_column(String(32), default="warning", nullable=False)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    report: Mapped[dict | None] = mapped_column(JSONType)
    occurrence_count: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    storm_count: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    storm_window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), nullable=False
    )
    alert_name: Mapped[str | None] = mapped_column(String(255))
    source: Mapped[str | None] = mapped_column(String(64))
    labels: Mapped[dict | None] = mapped_column(JSONType)
    annotations: Mapped[dict | None] = mapped_column(JSONType)
    raw_alert: Mapped[dict | None] = mapped_column(JSONType)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    storm_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IncidentEvidence(Base):
    __tablename__ = "incident_evidence"
    __table_args__ = (Index("ix_incident_evidence_incident", "incident_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(128), nullable=False)
    locator: Mapped[str] = mapped_column(String(512), nullable=False)
    excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    query: Mapped[str | None] = mapped_column(Text)
    score: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class IncidentFeedback(Base):
    __tablename__ = "incident_feedback"
    __table_args__ = (
        Index(
            "ix_incident_feedback_tenant_incident",
            "tenant_id",
            "incident_id",
        ),
        Index(
            "ix_incident_feedback_tenant_rating", "tenant_id", "rating"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    rating: Mapped[str] = mapped_column(String(16), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class KnowledgeCase(Base, TimestampMixin):
    __tablename__ = "knowledge_cases"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "incident_id",
            name="uq_knowledge_cases_tenant_incident",
        ),
        Index(
            "ix_knowledge_cases_tenant_status",
            "tenant_id",
            "status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("incidents.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    service: Mapped[str | None] = mapped_column(String(255))
    summary: Mapped[str] = mapped_column(
        Text, default="", server_default="", nullable=False
    )
    root_cause: Mapped[str] = mapped_column(
        Text, default="", server_default="", nullable=False
    )
    resolution: Mapped[str] = mapped_column(
        Text, default="", server_default="", nullable=False
    )
    feedback_rating: Mapped[str] = mapped_column(
        String(16), nullable=False
    )
    feedback_comment: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        default="active",
        server_default="active",
        nullable=False,
    )


class AlertEvent(Base):
    __tablename__ = "alert_events"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_alert_events_tenant_idempotency"
        ),
        Index("ix_alert_events_tenant_received", "tenant_id", "received_at"),
        Index("ix_alert_events_incident", "incident_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    source_event_key: Mapped[str | None] = mapped_column(String(128))
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSONType)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), nullable=False
    )


class NotificationDelivery(Base, TimestampMixin):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_notification_deliveries_tenant_idempotency",
        ),
        Index(
            "ix_notification_deliveries_status_next", "status", "next_attempt_at"
        ),
        Index("ix_notification_deliveries_incident", "incident_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    channel: Mapped[str] = mapped_column(String(64), nullable=False)
    event: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default="pending", server_default="pending", nullable=False
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), nullable=False
    )
    last_error: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict | None] = mapped_column(JSONType)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (Index("ix_agent_runs_tenant_started", "tenant_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    incident_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("incidents.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="running", nullable=False)
    model: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    input: Mapped[dict | None] = mapped_column(JSONType)
    output: Mapped[dict | None] = mapped_column(JSONType)
    evidence: Mapped[list | None] = mapped_column(JSONType)
    tool_calls: Mapped[list | None] = mapped_column(JSONType)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_tenant_created", "tenant_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(64))
    resource_id: Mapped[str | None] = mapped_column(String(128))
    detail: Mapped[dict | None] = mapped_column(JSONType)
    ip: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class ChangeEvent(Base):
    __tablename__ = "change_events"
    __table_args__ = (
        Index("ix_changes_tenant_service_time", "tenant_id", "service", "occurred_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    service: Mapped[str] = mapped_column(String(255), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str | None] = mapped_column(String(128))
    previous_version: Mapped[str | None] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class LogSourceConfig(Base, TimestampMixin):
    __tablename__ = "log_source_configs"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "name",
            name="uq_log_source_configs_tenant_name",
        ),
        Index(
            "ix_log_source_configs_tenant_enabled",
            "tenant_id",
            "enabled",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=new_id
    )
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    config: Mapped[dict] = mapped_column(JSONType, nullable=False)


class LogCluster(Base, TimestampMixin):
    __tablename__ = "log_clusters"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "service", "fingerprint", name="uq_clusters_tenant_service_fingerprint"
        ),
        Index("ix_clusters_tenant_service", "tenant_id", "service", "last_seen"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    service: Mapped[str | None] = mapped_column(String(255))
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    template: Mapped[str] = mapped_column(Text, nullable=False)
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    baseline_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_new: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Service(Base, TimestampMixin):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_services_tenant_name"),
        Index("ix_services_tenant_active", "tenant_id", "is_active"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    entry: Mapped[dict] = mapped_column(JSONType, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Repo(Base, TimestampMixin):
    __tablename__ = "repos"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "provider", "name", name="uq_repos_tenant_provider_name"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    credential_env: Mapped[str | None] = mapped_column(String(128))
    path_prefix: Mapped[str] = mapped_column(
        String(512), default="", server_default="", nullable=False
    )
    default_language: Mapped[str | None] = mapped_column(String(32))


class RepoCommit(Base, TimestampMixin):
    __tablename__ = "repo_commits"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "repo_id", "commit", name="uq_repo_commits_tenant_repo_commit"
        ),
        Index("ix_repo_commits_repo_status", "repo_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    repo_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("repos.id", ondelete="CASCADE"), nullable=False
    )
    commit: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default="pending", nullable=False
    )
    error: Mapped[str | None] = mapped_column(Text)
    symbol_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    chunk_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    truncated_files: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    embedded_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CodeSymbol(Base):
    __tablename__ = "code_symbols"
    __table_args__ = (
        Index("ix_code_symbols_lookup", "tenant_id", "repo_id", "commit", "path"),
        Index("ix_code_symbols_symbol", "tenant_id", "repo_id", "commit", "symbol"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    repo_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("repos.id", ondelete="CASCADE"), nullable=False
    )
    commit: Mapped[str] = mapped_column(String(64), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    symbol: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    doc: Mapped[str | None] = mapped_column(Text)


class CodeEmbedding(Base):
    __tablename__ = "code_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "chunk_id", "model", name="uq_code_embeddings_chunk_model"
        ),
        Index(
            "ix_code_embeddings_lookup", "tenant_id", "repo_id", "commit"
        ),
        Index(
            "ix_code_embeddings_model",
            "tenant_id",
            "repo_id",
            "commit",
            "model",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    repo_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("repos.id", ondelete="CASCADE"), nullable=False
    )
    commit: Mapped[str] = mapped_column(String(64), nullable=False)
    chunk_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("code_chunks.id", ondelete="CASCADE"),
        nullable=False,
    )
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(VectorType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class CodeChunk(Base):
    __tablename__ = "code_chunks"
    __table_args__ = (
        Index("ix_code_chunks_lookup", "tenant_id", "repo_id", "commit"),
        Index("ix_code_chunks_path", "tenant_id", "repo_id", "commit", "path"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    repo_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("repos.id", ondelete="CASCADE"), nullable=False
    )
    commit: Mapped[str] = mapped_column(String(64), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    symbol: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


__all__ = [
    "AgentRun",
    "AlertEvent",
    "AuditLog",
    "Base",
    "ChangeEvent",
    "CodeChunk",
    "CodeEmbedding",
    "CodeSymbol",
    "Incident",
    "IncidentEvidence",
    "IncidentFeedback",
    "KnowledgeCase",
    "LogCluster",
    "LogSourceConfig",
    "NotificationDelivery",
    "Repo",
    "RepoCommit",
    "Service",
    "Tenant",
    "VectorType",
]
