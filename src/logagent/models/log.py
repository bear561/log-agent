# -*- coding: utf-8 -*-
"""
@File    : src/logagent/models/log.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 日志领域模型：事件、查询、字段过滤、聚合桶与源能力
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from logagent.utils.time import ensure_utc

# 各日志格式的级别别名统一映射到内部级别
LEVEL_ALIASES = {
    "warning": "warn",
    "warn": "warn",
    "err": "error",
    "error": "error",
    "fatal": "error",
    "critical": "error",
    "crit": "error",
    "information": "info",
    "info": "info",
    "debug": "debug",
    "trace": "trace",
}


def normalize_level(value: str | None) -> str | None:
    """把各日志格式的级别别名归一化为内部级别（warn/error/info/debug/trace）。"""
    if not value:
        return None
    normalized = value.strip().lower()
    return LEVEL_ALIASES.get(normalized, normalized)


class FieldOp(StrEnum):
    EQ = "eq"
    NE = "ne"
    CONTAINS = "contains"
    PREFIX = "prefix"
    IN = "in"
    RANGE = "range"


class FieldFilter(BaseModel):
    field: str = Field(min_length=1, max_length=128)
    op: FieldOp
    value: Any = None


class LogEvent(BaseModel):
    """跨后端的统一日志记录。"""

    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    ts: datetime
    service: str | None = None
    level: str | None = None
    message: str = ""
    trace_id: str | None = None
    span_id: str | None = None
    host: str | None = None
    attrs: dict[str, Any] = Field(default_factory=dict)
    raw: str | None = None

    @field_validator("ts")
    @classmethod
    def _validate_ts(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("level")
    @classmethod
    def _normalize_level(cls, value: str | None) -> str | None:
        return normalize_level(value)


class LogQuery(BaseModel):
    """与后端无关的查询 DSL。LLM 只能产出这种结构。"""

    services: list[str] = Field(default_factory=list)
    levels: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    filters: list[FieldFilter] = Field(default_factory=list)
    start: datetime
    end: datetime
    limit: int = Field(default=100, ge=1, le=500)
    order: Literal["asc", "desc"] = "desc"

    @field_validator("start", "end")
    @classmethod
    def _validate_time(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("levels")
    @classmethod
    def _normalize_levels(cls, values: list[str]) -> list[str]:
        normalized = [normalize_level(value) for value in values]
        return [value for value in normalized if value]

    @model_validator(mode="after")
    def _check_window(self) -> LogQuery:
        if self.start >= self.end:
            raise ValueError("start 必须早于 end")
        return self


class SourceCapabilities(BaseModel):
    search: bool = True
    aggregate: bool = False
    tail: bool = False
    field_schema: bool = False
    max_range_hours: int = 24


class Bucket(BaseModel):
    key: dict[str, str]
    count: int


class FieldInfo(BaseModel):
    name: str
    type: str = "string"
    description: str | None = None
