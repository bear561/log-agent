# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/checkpointer.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Postgres 检查点存储：序列化器与连接配置
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from logagent.config import Settings
from logagent.graph.budget import BudgetState
from logagent.models.agent import (
    ChatAnswer,
    CriticOutput,
    InvestigationPlan,
    NodeError,
    ReportDraft,
)
from logagent.models.incident import (
    AlertPayload,
    Confidence,
    Critique,
    CritiqueVerdict,
    Evidence,
    EvidenceKind,
    Hypothesis,
    HypothesisCategory,
    IncidentReport,
    Severity,
)
from logagent.models.log import LogEvent, LogQuery

# AgentState 中的自定义类型必须注册到检查点 msgpack 反序列化白名单，
# 否则未来 LangGraph 版本会阻止崩溃恢复。
_CHECKPOINT_TYPES = (
    BudgetState,
    InvestigationPlan,
    ChatAnswer,
    CriticOutput,
    NodeError,
    ReportDraft,
    AlertPayload,
    Confidence,
    Critique,
    CritiqueVerdict,
    Evidence,
    EvidenceKind,
    IncidentReport,
    Hypothesis,
    HypothesisCategory,
    Severity,
    LogQuery,
    LogEvent,
)


def build_serializer() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=list(_CHECKPOINT_TYPES))


def _psycopg_dsn(database_url: str) -> str:
    """LangGraph 的 Postgres saver 只接受原生 psycopg DSN，不接受 SQLAlchemy URL。"""
    return database_url.replace("postgresql+psycopg://", "postgresql://").replace(
        "postgresql+asyncpg://", "postgresql://"
    )


@asynccontextmanager
async def make_checkpointer(settings: Settings) -> AsyncIterator:
    """按配置产出内存或 Postgres 检查点存储器；Postgres 模式会先建表。"""
    serde = build_serializer()
    if settings.checkpointer == "memory":
        yield MemorySaver(serde=serde)
        return
    async with AsyncPostgresSaver.from_conn_string(
        _psycopg_dsn(settings.database_url), serde=serde
    ) as saver:
        await saver.setup()
        yield saver


__all__ = ["build_serializer", "make_checkpointer"]
