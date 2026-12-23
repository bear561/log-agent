# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/file.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 文件日志源：JSONL/纯文本解析、检索与聚合
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from logagent.models.log import (
    Bucket,
    FieldInfo,
    LogEvent,
    LogQuery,
    SourceCapabilities,
    normalize_level,
)
from logagent.sources.base import LogSource
from logagent.sources.querying import aggregate_events, apply_query, get_field
from logagent.utils.time import ensure_utc, utcnow

_TIMESTAMP_AT_START = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
)
_LEVEL_IN_TEXT = re.compile(
    r"\b(TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL)\b", re.IGNORECASE
)

_TS_KEYS = ("ts", "timestamp", "@timestamp", "time", "datetime")
_SERVICE_KEYS = ("service", "service_name", "app", "application")
_LEVEL_KEYS = ("level", "severity", "loglevel", "log_level")
_MESSAGE_KEYS = ("message", "msg", "log")
_TRACE_KEYS = ("trace_id", "traceId", "traceID")
_SPAN_KEYS = ("span_id", "spanId", "spanID")
_HOST_KEYS = ("host", "hostname", "instance")
_KNOWN_KEYS = {
    *_TS_KEYS,
    *_SERVICE_KEYS,
    *_LEVEL_KEYS,
    *_MESSAGE_KEYS,
    *_TRACE_KEYS,
    *_SPAN_KEYS,
    *_HOST_KEYS,
    "attrs",
    "id",
}


def _first(payload: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """按候选键顺序取第一个非空值，用于兼容不同日志字段别名。"""
    for key in keys:
        value = payload.get(key)
        if value not in (None, ""):
            return value
    return None


def _parse_timestamp(value: Any) -> datetime | None:
    """解析 ISO8601 字符串或秒/毫秒时间戳为 UTC datetime，失败返回 None。"""
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e11:  # 毫秒时间戳
            seconds /= 1000.0
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None

    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return ensure_utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def _stringify(value: Any) -> str:
    """把任意 JSON 标量/对象转为字符串，None 返回空串。"""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, default=str)


class FileSource(LogSource):
    """JSONL / 纯文本日志文件适配器。

    JSON 行通过常见字段别名映射到 LogEvent；纯文本行则用正则识别时间戳和级别。
    """

    def __init__(
        self,
        path: str | Path,
        *,
        name: str = "file",
        default_service: str | None = None,
        encoding: str = "utf-8",
    ) -> None:
        self.path = Path(path).expanduser()
        self.name = name
        self.default_service = default_service
        self.encoding = encoding
        self._cache: tuple[int, int, list[LogEvent]] | None = None

    def capabilities(self) -> SourceCapabilities:
        """声明文件源支持检索、聚合与字段 schema，时间窗上限 168 小时。"""
        return SourceCapabilities(
            search=True,
            aggregate=True,
            tail=False,
            field_schema=True,
            max_range_hours=168,
        )

    async def search(self, query: LogQuery) -> list[LogEvent]:
        """在工作线程加载文件后执行内存查询。"""
        events = await asyncio.to_thread(self._load)
        return apply_query(events, query)

    async def aggregate(self, query: LogQuery, group_by: list[str]) -> list[Bucket]:
        events = await asyncio.to_thread(self._load)
        return aggregate_events(events, query, group_by)

    async def fields(self, service: str | None = None) -> list[FieldInfo]:
        """基于前 200 条日志汇总可用字段名。"""
        events = await asyncio.to_thread(self._load)
        names = {"ts", "service", "level", "message", "trace_id", "host"}
        for event in events[:200]:
            names.update(event.attrs.keys())
        return [FieldInfo(name=name) for name in sorted(names)]

    async def health(self) -> bool:
        return self.path.is_file()

    def _load(self) -> list[LogEvent]:
        """逐行解析文件，并按 mtime/size 缓存解析结果避免重复读取。"""
        if not self.path.is_file():
            return []

        stat = self.path.stat()
        if (
            self._cache is not None
            and self._cache[0] == stat.st_mtime_ns
            and self._cache[1] == stat.st_size
        ):
            return self._cache[2]

        events: list[LogEvent] = []
        with self.path.open("r", encoding=self.encoding, errors="replace") as handle:
            for line_no, line in enumerate(handle, start=1):
                event = self._parse_line(line, line_no)
                if event is not None:
                    events.append(event)

        self._cache = (stat.st_mtime_ns, stat.st_size, events)
        return events

    def _parse_line(self, line: str, line_no: int) -> LogEvent | None:
        """解析单行：合法 JSON 对象走结构化映射，否则按纯文本规则解析。"""
        stripped = line.strip()
        if not stripped:
            return None

        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            payload = None

        if isinstance(payload, dict):
            return self._from_mapping(payload, stripped, line_no)
        return self._from_text(stripped, line_no)

    def _from_mapping(
        self, payload: dict[str, Any], raw: str, line_no: int
    ) -> LogEvent:
        """把 JSON 行映射为 LogEvent，未知字段收进 attrs。"""
        timestamp = _parse_timestamp(_first(payload, _TS_KEYS)) or utcnow()
        message = _first(payload, _MESSAGE_KEYS)
        attrs: dict[str, Any] = {}
        raw_attrs = payload.get("attrs")
        if isinstance(raw_attrs, dict):
            attrs.update(raw_attrs)
        for key, value in payload.items():
            if key not in _KNOWN_KEYS:
                attrs[key] = value

        event_id = payload.get("id")
        return LogEvent(
            id=str(event_id) if event_id is not None else f"{self.name}:{line_no}",
            ts=timestamp,
            service=_first(payload, _SERVICE_KEYS) or self.default_service,
            level=normalize_level(_stringify(_first(payload, _LEVEL_KEYS)) or None),
            message=_stringify(message),
            trace_id=_stringify(_first(payload, _TRACE_KEYS)) or None,
            span_id=_stringify(_first(payload, _SPAN_KEYS)) or None,
            host=_stringify(_first(payload, _HOST_KEYS)) or None,
            attrs=attrs,
            raw=raw,
        )

    def _from_text(self, line: str, line_no: int) -> LogEvent:
        """把纯文本行解析为 LogEvent，尝试识别行首时间戳与日志级别。"""
        timestamp = utcnow()
        match = _TIMESTAMP_AT_START.match(line)
        if match:
            parsed = _parse_timestamp(match.group(1))
            if parsed is not None:
                timestamp = parsed

        level_match = _LEVEL_IN_TEXT.search(line)
        return LogEvent(
            id=f"{self.name}:{line_no}",
            ts=timestamp,
            service=self.default_service,
            level=normalize_level(level_match.group(1)) if level_match else None,
            message=line,
            raw=line,
        )

    # 保留用于调试/内省。
    def sample(self, limit: int = 10) -> list[dict[str, Any]]:
        """返回文件末尾若干条事件的字典形式，便于调试查看。"""
        events = self._load()[-limit:]
        return [
            {
                "ts": event.ts.isoformat(),
                "service": event.service,
                "level": event.level,
                "message": event.message[:200],
                **{"attrs": event.attrs},
            }
            for event in events
        ]

    def _field_names(self) -> list[str]:
        """汇总文件内全部 attrs 字段名（排序去重）。"""
        events = self._load()
        return sorted({field for event in events for field in event.attrs})


__all__ = ["FileSource", "get_field"]
