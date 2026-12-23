# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/loki.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7a Loki 日志源适配器：内部 DSL 构造 LogQL，HTTP query_range 查询与事件归一化
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from logagent.models.log import (
    Bucket,
    FieldInfo,
    LogEvent,
    LogQuery,
    SourceCapabilities,
    normalize_level,
)
from logagent.sources.base import LogSource
from logagent.sources.querying import aggregate_events, apply_query

_NANOS_PER_SECOND = 1_000_000_000
_MAX_SERVER_LIMIT = 5000


_RE2_META = re.compile(r"([\\.^$*+?()\[\]{}|])")


def _regex_escape(value: str) -> str:
    """转义 RE2 元字符，避免用户输入改变 LogQL 正则语义。"""
    # 仅转义 RE2 元字符；连字符在 [] 外无需转义且 RE2 不接受不必要转义
    return _RE2_META.sub(r"\\\1", value)


def _quote_logql(value: str) -> str:
    """转义 LogQL 双引号字符串中的反斜杠与引号。"""
    return value.replace("\\", "\\\\").replace('"', '\\"')


class LokiSource(LogSource):
    """Loki HTTP API 适配器（只读；LogQL 只由内部 DSL 生成）。"""

    def __init__(
        self,
        base_url: str,
        *,
        name: str = "loki",
        tenant_id: str | None = None,
        token: str | None = None,
        timeout: float = 10.0,
        max_range_hours: int = 168,
        service_label: str = "service",
        level_label: str = "level",
        host_label: str = "host",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        cleaned = base_url.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("loki base_url 必须以 http:// 或 https:// 开头")
        self.name = name
        self._base_url = cleaned
        self._query_url = f"{cleaned}/loki/api/v1/query_range"
        self._ready_url = f"{cleaned}/ready"
        self._tenant_id = tenant_id
        self._token = token
        self._timeout = timeout
        self._max_range_hours = max(1, int(max_range_hours))
        self._service_label = service_label
        self._level_label = level_label
        self._host_label = host_label
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None

    def capabilities(self) -> SourceCapabilities:
        """声明 Loki 适配器支持检索、聚合与字段 schema。"""
        return SourceCapabilities(
            search=True,
            aggregate=True,
            tail=False,
            field_schema=True,
            max_range_hours=self._max_range_hours,
        )

    def _headers(self) -> dict[str, str]:
        """构造请求头，按配置附加多租户 ID 与 Bearer Token。"""
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if self._tenant_id:
            headers["X-Scope-OrgID"] = self._tenant_id
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _check_window(self, query: LogQuery) -> None:
        """校验查询时间窗不超过该源配置的 max_range_hours 上限。"""
        span = (query.end - query.start).total_seconds()
        if span > self._max_range_hours * 3600:
            raise ValueError(
                f"时间窗超过该日志源上限 {self._max_range_hours} 小时"
            )

    def build_logql(self, query: LogQuery) -> str:
        """把内部查询 DSL 翻译为 LogQL（仅服务/级别标签与关键词行过滤）。"""
        label_filters: list[str] = []
        if query.services:
            services = "|".join(_regex_escape(item) for item in query.services)
            label_filters.append(
                f'{self._service_label}=~"{_quote_logql(services)}"'
            )
        else:
            label_filters.append(f'{self._service_label}=~".+"')
        levels = [item for item in query.levels if item]
        if levels:
            level_pattern = "|".join(_regex_escape(item) for item in levels)
            label_filters.append(
                f'{self._level_label}=~"{_quote_logql(level_pattern)}"'
            )
        logql = "{" + ", ".join(label_filters) + "}"
        for keyword in query.keywords:
            if not keyword:
                continue
            logql += f' |~ "(?i){_quote_logql(_regex_escape(keyword))}"'
        return logql

    async def _fetch_events(
        self, query: LogQuery, *, server_limit: int
    ) -> list[LogEvent]:
        """调用 Loki query_range 拉取原始行并解析为事件列表。"""
        self._check_window(query)
        payload = {
            "query": self.build_logql(query),
            "start": str(int(query.start.timestamp() * _NANOS_PER_SECOND)),
            "end": str(int(query.end.timestamp() * _NANOS_PER_SECOND)),
            "limit": str(min(max(1, server_limit), _MAX_SERVER_LIMIT)),
            "direction": "backward" if query.order == "desc" else "forward",
        }
        try:
            response = await self._client.post(
                self._query_url, data=payload, headers=self._headers()
            )
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(
                f"loki request failed: {type(exc).__name__}"
            ) from None
        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"loki query failed: HTTP {response.status_code}"
            )
        try:
            body = response.json()
        except ValueError:
            raise RuntimeError("loki response malformed") from None
        return self._parse_body(body)

    def _parse_body(self, body: Any) -> list[LogEvent]:
        """解析 query_range 响应中的 streams/values 结构为事件列表。"""
        if not isinstance(body, dict):
            raise RuntimeError("loki response malformed")
        data = body.get("data")
        result = data.get("result") if isinstance(data, dict) else None
        if not isinstance(result, list):
            return []
        events: list[LogEvent] = []
        for stream in result:
            if not isinstance(stream, dict):
                continue
            labels = stream.get("stream")
            if not isinstance(labels, dict):
                labels = {}
            values = stream.get("values")
            if not isinstance(values, list):
                continue
            for entry in values:
                event = self._entry_to_event(labels, entry)
                if event is not None:
                    events.append(event)
        return events

    def _entry_to_event(
        self, labels: Mapping[str, Any], entry: Any
    ) -> LogEvent | None:
        """把一条 Loki 日志（纳秒时间戳 + 文本行）归一化为 LogEvent。"""
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            return None
        raw_ns, raw_line = entry[0], entry[1]
        try:
            timestamp = datetime.fromtimestamp(
                int(raw_ns) / _NANOS_PER_SECOND, tz=UTC
            )
        except (TypeError, ValueError, OverflowError, OSError):
            return None
        line = raw_line if isinstance(raw_line, str) else str(raw_line)

        parsed: dict[str, Any] = {}
        stripped = line.strip()
        if stripped.startswith("{"):
            try:
                loaded = json.loads(stripped)
            except json.JSONDecodeError:
                loaded = None
            if isinstance(loaded, dict):
                parsed = loaded

        def pick(*keys: str) -> Any:
            """按候选字段顺序从解析后的 JSON 行中取第一个非空值。"""
            for key in keys:
                value = parsed.get(key)
                if value not in (None, ""):
                    return value
            return None

        attrs: dict[str, Any] = {}
        known_labels = {
            self._service_label,
            self._level_label,
            self._host_label,
            "trace_id",
        }
        for key, value in labels.items():
            if key not in known_labels:
                attrs[str(key)] = value
        raw_attrs = parsed.get("attrs")
        if isinstance(raw_attrs, dict):
            attrs.update(raw_attrs)
        known_parsed = {
            "message",
            "msg",
            "log",
            "level",
            "severity",
            "service",
            "service_name",
            "app",
            "host",
            "hostname",
            "trace_id",
            "traceId",
            "attrs",
        }
        for key, value in parsed.items():
            if key not in known_parsed and key not in attrs:
                attrs[str(key)] = value

        service = labels.get(self._service_label) or pick(
            "service", "service_name", "app"
        )
        level = normalize_level(
            str(
                labels.get(self._level_label)
                or pick("level", "severity")
                or ""
            )
            or None
        )
        host = labels.get(self._host_label) or pick("host", "hostname")
        trace_id = labels.get("trace_id") or pick("trace_id", "traceId")
        message = pick("message", "msg", "log")
        digest = hashlib.sha1(line.encode("utf-8")).hexdigest()[:8]
        return LogEvent(
            id=f"{self.name}:{raw_ns}:{digest}",
            ts=timestamp,
            service=str(service) if service is not None else None,
            level=level,
            message=str(message) if message is not None else line,
            trace_id=str(trace_id) if trace_id is not None else None,
            host=str(host) if host is not None else None,
            attrs=attrs,
            raw=line,
        )

    async def search(self, query: LogQuery) -> list[LogEvent]:
        server_limit = min(max(query.limit * 5, 200), _MAX_SERVER_LIMIT)
        events = await self._fetch_events(query, server_limit=server_limit)
        return apply_query(events, query)

    async def aggregate(
        self, query: LogQuery, group_by: list[str]
    ) -> list[Bucket]:
        """拉取上限内事件后在本地按字段分组计数。"""
        events = await self._fetch_events(
            query, server_limit=_MAX_SERVER_LIMIT
        )
        return aggregate_events(events, query, group_by)

    async def fields(self, service: str | None = None) -> list[FieldInfo]:
        """返回 Loki 映射后固定暴露的字段清单。"""
        del service
        return [
            FieldInfo(name="ts", type="datetime"),
            FieldInfo(name="service"),
            FieldInfo(name="level"),
            FieldInfo(name="message"),
            FieldInfo(name="trace_id"),
            FieldInfo(name="host"),
            FieldInfo(name="attrs", type="object"),
        ]

    async def health(self) -> bool:
        """访问 /ready 判断 Loki 是否可用。"""
        try:
            response = await self._client.get(
                self._ready_url, headers=self._headers()
            )
        except (httpx.HTTPError, ValueError):
            return False
        return 200 <= response.status_code < 300

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


__all__ = ["LokiSource"]
