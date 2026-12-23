# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/configs.py
@Time    : 2026-12-23
@Author  : Xiong Jie
@Desc    : 管理端日志源配置：类型校验、脱敏输出与按配置构建日志源实例
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from logagent.sources.base import LogSource
from logagent.sources.clickhouse import ClickHouseSource
from logagent.sources.elasticsearch import ElasticsearchSource
from logagent.sources.file import FileSource
from logagent.sources.loki import LokiSource

SourceKind = Literal["file", "loki", "clickhouse", "elasticsearch"]
SOURCE_KINDS: tuple[SourceKind, ...] = (
    "file",
    "loki",
    "clickhouse",
    "elasticsearch",
)
RESERVED_SOURCE_NAMES = frozenset(
    {"fake", "file", "loki", "clickhouse", "elasticsearch"}
)
SOURCE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "file": (),
    "loki": ("token",),
    "clickhouse": ("password",),
    "elasticsearch": ("password", "api_key"),
}
_OPTIONAL_FIELDS: dict[str, tuple[str, ...]] = {
    "file": ("default_service", "encoding"),
    "loki": ("tenant_id", "token"),
    "clickhouse": ("user", "password"),
    "elasticsearch": ("user", "password", "api_key"),
}


class SourceConfigError(ValueError):
    """日志源配置非法（消息不包含凭据输入值）。"""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class FileSourceSettings(_StrictModel):
    path: str = Field(min_length=1, max_length=1024)
    default_service: str | None = Field(default=None, max_length=255)
    encoding: str = Field(default="utf-8", max_length=32)


class LokiSourceSettings(_StrictModel):
    base_url: str = Field(min_length=1, max_length=1024)
    tenant_id: str | None = Field(default=None, max_length=128)
    token: str | None = Field(default=None, max_length=4096)
    timeout_seconds: float = Field(default=10.0, ge=0.1, le=120)
    max_range_hours: int = Field(default=168, ge=1, le=720)

    @field_validator("base_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url 必须以 http:// 或 https:// 开头")
        return value.rstrip("/")


class ClickHouseSourceSettings(_StrictModel):
    url: str = Field(min_length=1, max_length=1024)
    database: str = Field(default="default", max_length=128)
    table: str = Field(default="logs", max_length=128)
    user: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=4096)
    timeout_seconds: float = Field(default=10.0, ge=0.1, le=120)
    max_range_hours: int = Field(default=168, ge=1, le=720)

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("url 必须以 http:// 或 https:// 开头")
        return value.rstrip("/")


class ElasticsearchSourceSettings(_StrictModel):
    url: str = Field(min_length=1, max_length=1024)
    index: str = Field(default="logs", min_length=1, max_length=255)
    user: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=4096)
    api_key: str | None = Field(default=None, max_length=4096)
    timeout_seconds: float = Field(default=10.0, ge=0.1, le=120)
    max_range_hours: int = Field(default=168, ge=1, le=720)
    timestamp_field: str = Field(default="@timestamp", max_length=128)
    service_field: str = Field(default="service", max_length=128)
    level_field: str = Field(default="level", max_length=128)
    message_field: str = Field(default="message", max_length=128)

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("url 必须以 http:// 或 https:// 开头")
        return value.rstrip("/")


_MODEL_BY_KIND: dict[str, type[_StrictModel]] = {
    "file": FileSourceSettings,
    "loki": LokiSourceSettings,
    "clickhouse": ClickHouseSourceSettings,
    "elasticsearch": ElasticsearchSourceSettings,
}


def _format_validation_errors(exc: ValidationError) -> str:
    """格式化校验错误，故意不回显 input/input_value 以免泄露凭据。"""
    # 不包含 input/input_value，避免回显凭据
    parts: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(item) for item in error.get("loc", ()))
        parts.append(f"{loc or '<config>'}: {error.get('msg', 'invalid')}")
    return "; ".join(parts)


def validate_source_name(name: str) -> str:
    """校验日志源名称格式并拒绝保留名称。"""
    if not isinstance(name, str) or not SOURCE_NAME_RE.match(name):
        raise SourceConfigError("invalid source name")
    if name in RESERVED_SOURCE_NAMES:
        raise SourceConfigError(
            "该名称为保留名称（fake/file/loki/clickhouse/elasticsearch）"
        )
    return name


def validate_source_config(
    kind: str,
    raw: object,
    *,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按 kind 校验并返回规范化配置；留空密钥沿用 existing 中的值。"""
    model = _MODEL_BY_KIND.get(kind)
    if model is None:
        raise SourceConfigError(f"unsupported source kind: {kind}")
    if not isinstance(raw, dict):
        raise SourceConfigError("config 必须是对象")
    data: dict[str, Any] = dict(raw)
    for secret in SECRET_FIELDS[kind]:
        value = data.get(secret)
        if (
            (value is None or (isinstance(value, str) and not value.strip()))
            and existing
            and existing.get(secret)
        ):
            data[secret] = existing[secret]
    try:
        validated = model.model_validate(data)
    except ValidationError as exc:
        raise SourceConfigError(
            f"invalid {kind} config: {_format_validation_errors(exc)}"
        ) from None
    dumped = validated.model_dump(exclude_none=True)
    for optional in _OPTIONAL_FIELDS.get(kind, ()):
        value = dumped.get(optional)
        if isinstance(value, str) and not value.strip():
            dumped.pop(optional, None)
    return dumped


def sanitize_source_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    """移除密钥字段，附加 *_configured 标记供管理端展示。"""
    sanitized = dict(config or {})
    for secret in SECRET_FIELDS.get(kind, ()):
        value = sanitized.pop(secret, None)
        sanitized[f"{secret}_configured"] = bool(value)
    return sanitized


def build_source(name: str, kind: str, config: dict[str, Any]) -> LogSource:
    """按已校验配置构建日志源实例。"""
    normalized = validate_source_config(kind, config)
    if kind == "file":
        return FileSource(
            normalized["path"],
            name=name,
            default_service=normalized.get("default_service"),
            encoding=normalized.get("encoding", "utf-8"),
        )
    if kind == "loki":
        return LokiSource(
            normalized["base_url"],
            name=name,
            tenant_id=normalized.get("tenant_id"),
            token=normalized.get("token"),
            timeout=float(normalized.get("timeout_seconds", 10.0)),
            max_range_hours=int(normalized.get("max_range_hours", 168)),
        )
    if kind == "clickhouse":
        return ClickHouseSource(
            normalized["url"],
            name=name,
            database=normalized.get("database", "default"),
            table=normalized.get("table", "logs"),
            user=normalized.get("user"),
            password=normalized.get("password"),
            timeout=float(normalized.get("timeout_seconds", 10.0)),
            max_range_hours=int(normalized.get("max_range_hours", 168)),
        )
    if kind == "elasticsearch":
        return ElasticsearchSource(
            normalized["url"],
            name=name,
            index=normalized.get("index", "logs"),
            user=normalized.get("user"),
            password=normalized.get("password"),
            api_key=normalized.get("api_key"),
            timeout=float(normalized.get("timeout_seconds", 10.0)),
            max_range_hours=int(normalized.get("max_range_hours", 168)),
            timestamp_field=normalized.get("timestamp_field", "@timestamp"),
            service_field=normalized.get("service_field", "service"),
            level_field=normalized.get("level_field", "level"),
            message_field=normalized.get("message_field", "message"),
        )
    raise SourceConfigError(f"unsupported source kind: {kind}")


async def aclose_source(source: LogSource) -> None:
    """安全关闭日志源的 HTTP 客户端等资源，忽略关闭异常。"""
    closer = getattr(source, "aclose", None)
    if callable(closer):
        try:
            await closer()
        except Exception:
            pass


__all__ = [
    "RESERVED_SOURCE_NAMES",
    "SECRET_FIELDS",
    "SOURCE_KINDS",
    "SOURCE_NAME_RE",
    "SourceConfigError",
    "SourceKind",
    "aclose_source",
    "build_source",
    "sanitize_source_config",
    "validate_source_config",
    "validate_source_name",
]
