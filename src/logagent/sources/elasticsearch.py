# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/elasticsearch.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7b Elasticsearch/OpenSearch 日志源适配器：只读 _search DSL、聚合与字段映射
"""

from __future__ import annotations

import base64
import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from logagent.models.log import (
    Bucket,
    FieldFilter,
    FieldInfo,
    FieldOp,
    LogEvent,
    LogQuery,
    SourceCapabilities,
    normalize_level,
)
from logagent.sources.base import LogSource
from logagent.sources.querying import apply_query
from logagent.utils.time import ensure_utc

_INDEX_RE = re.compile(r"^[A-Za-z0-9_.*,-]{1,255}$")
_FIELD_RE = re.compile(r"^[A-Za-z_@][A-Za-z0-9_.@-]*$")
_COMMON_TIMESTAMPS = ("@timestamp", "ts", "timestamp", "time")
_COMMON_SERVICES = ("service", "service_name", "app", "application")
_COMMON_LEVELS = ("level", "severity", "log_level")
_COMMON_MESSAGES = ("message", "msg", "log")
_COMMON_TRACES = ("trace_id", "traceId", "traceID")
_COMMON_HOSTS = ("host", "hostname", "instance")


def _validate_field(value: str) -> str:
    """校验 Elasticsearch 字段名仅含合法字符，防止 DSL 注入。"""
    if not isinstance(value, str) or not _FIELD_RE.match(value):
        raise ValueError(f"invalid elasticsearch field: {value!r}")
    return value


def _escape_wildcard(value: object) -> str:
    """转义通配符查询中的 * ? 与控制字符，避免用户输入改变查询语义。"""
    text = str(value)
    return (
        text.replace("\\", "\\\\")
        .replace("*", "\\*")
        .replace("?", "\\?")
    )


def _parse_timestamp(value: object) -> datetime:
    """解析 ES 文档时间戳（秒/毫秒/ISO8601），无法解析时抛错。"""
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e11:
            seconds /= 1000.0
        return datetime.fromtimestamp(seconds, tz=UTC)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            return ensure_utc(datetime.fromisoformat(text))
        except ValueError:
            pass
    raise RuntimeError("elasticsearch row has invalid timestamp")


def _first(source: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """按候选字段顺序取第一个非空值，兼容不同日志 schema 的字段别名。"""
    for key in keys:
        value = source.get(key)
        if value not in (None, ""):
            return value
    return None


class ElasticsearchSource(LogSource):
    """Elasticsearch / OpenSearch `_search` 适配器（只读 DSL）。"""

    def __init__(
        self,
        base_url: str,
        *,
        name: str = "elasticsearch",
        index: str = "logs",
        user: str | None = None,
        password: str | None = None,
        api_key: str | None = None,
        timeout: float = 10.0,
        max_range_hours: int = 168,
        timestamp_field: str = "@timestamp",
        service_field: str = "service",
        level_field: str = "level",
        message_field: str = "message",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        cleaned = base_url.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError(
                "elasticsearch base_url 必须以 http:// 或 https:// 开头"
            )
        if not _INDEX_RE.match(index):
            raise ValueError("invalid elasticsearch index")
        self.name = name
        self._base_url = cleaned
        self._index = index
        self._url = (
            f"{cleaned}/{quote(index, safe='*,-_.')}/_search"
        )
        self._health_url = f"{cleaned}/_cluster/health"
        self._user = user
        self._password = password
        self._api_key = api_key
        self._timeout = timeout
        self._max_range_hours = max(1, int(max_range_hours))
        self._timestamp_field = _validate_field(timestamp_field)
        self._service_field = _validate_field(service_field)
        self._level_field = _validate_field(level_field)
        self._message_field = _validate_field(message_field)
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None

    def capabilities(self) -> SourceCapabilities:
        """声明 ES 适配器支持检索、聚合与字段 schema。"""
        return SourceCapabilities(
            search=True,
            aggregate=True,
            tail=False,
            field_schema=True,
            max_range_hours=self._max_range_hours,
        )

    def _headers(self) -> dict[str, str]:
        """构造认证头：优先 ApiKey，其次 Basic 用户名密码。"""
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"ApiKey {self._api_key}"
        elif self._user or self._password:
            token = base64.b64encode(
                f"{self._user or ''}:{self._password or ''}".encode()
            ).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        return headers

    def _check_window(self, query: LogQuery) -> None:
        """校验查询时间窗不超过该源配置的 max_range_hours 上限。"""
        span = (query.end - query.start).total_seconds()
        if span > self._max_range_hours * 3600:
            raise ValueError(
                f"时间窗超过该日志源上限 {self._max_range_hours} 小时"
            )

    def _filter_clause(self, flt: FieldFilter) -> dict[str, Any]:
        """把单字段过滤条件翻译为 ES Query DSL 子句。"""
        field = _validate_field(flt.field)
        value = flt.value
        if flt.op is FieldOp.EQ:
            return {"term": {field: value}}
        if flt.op is FieldOp.NE:
            return {"bool": {"must_not": [{"term": {field: value}}]}}
        if flt.op is FieldOp.CONTAINS:
            return {
                "wildcard": {
                    field: {
                        "value": f"*{_escape_wildcard(value)}*",
                        "case_insensitive": True,
                    }
                }
            }
        if flt.op is FieldOp.PREFIX:
            return {
                "wildcard": {
                    field: {
                        "value": f"{_escape_wildcard(value)}*",
                        "case_insensitive": True,
                    }
                }
            }
        if flt.op is FieldOp.IN:
            if not isinstance(value, (list, tuple, set)):
                raise ValueError("IN filter requires a list value")
            items = list(value)
            if not items:
                return {"match_none": {}}
            return {"terms": {field: items}}
        if flt.op is FieldOp.RANGE:
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError("RANGE filter requires a [low, high] value")
            return {"range": {field: {"gte": value[0], "lte": value[1]}}}
        return {"match_none": {}}

    def _build_query(self, query: LogQuery) -> dict[str, Any]:
        """由内部 DSL 构造 bool.filter 查询（时间窗、服务、级别、过滤与关键词）。"""
        filters: list[dict[str, Any]] = [
            {
                "range": {
                    self._timestamp_field: {
                        "gte": ensure_utc(query.start).isoformat(),
                        "lte": ensure_utc(query.end).isoformat(),
                    }
                }
            }
        ]
        if query.services:
            filters.append(
                {"terms": {self._service_field: list(query.services)}}
            )
        levels = [normalize_level(item) for item in query.levels]
        levels = [item for item in levels if item]
        if levels:
            filters.append({"terms": {self._level_field: levels}})
        for flt in query.filters:
            filters.append(self._filter_clause(flt))
        for keyword in query.keywords:
            if not keyword:
                continue
            filters.append(
                {
                    "wildcard": {
                        self._message_field: {
                            "value": f"*{_escape_wildcard(keyword)}*",
                            "case_insensitive": True,
                        }
                    }
                }
            )
        return {"bool": {"filter": filters}}

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        """向 _search 发送 JSON 请求并校验响应为对象。"""
        try:
            response = await self._client.post(
                self._url, json=body, headers=self._headers()
            )
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(
                f"elasticsearch request failed: {type(exc).__name__}"
            ) from None
        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"elasticsearch query failed: HTTP {response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError("elasticsearch response malformed") from None
        if not isinstance(payload, dict):
            raise RuntimeError("elasticsearch response malformed")
        return payload

    def _hit_to_event(self, hit: dict[str, Any]) -> LogEvent:
        """把单条 ES hit 文档映射为 LogEvent，未识别字段放进 attrs。"""
        source = hit.get("_source")
        if not isinstance(source, dict):
            source = {}
        timestamp_value = source.get(self._timestamp_field)
        if timestamp_value in (None, ""):
            timestamp_value = _first(source, _COMMON_TIMESTAMPS)
        timestamp = _parse_timestamp(timestamp_value)
        service = source.get(self._service_field)
        if service in (None, ""):
            service = _first(source, _COMMON_SERVICES)
        level_raw = source.get(self._level_field)
        if level_raw in (None, ""):
            level_raw = _first(source, _COMMON_LEVELS)
        message = source.get(self._message_field)
        if message in (None, ""):
            message = _first(source, _COMMON_MESSAGES)
        trace_id = _first(source, _COMMON_TRACES)
        host = _first(source, _COMMON_HOSTS)
        attrs: dict[str, Any] = {}
        raw_attrs = source.get("attrs")
        if isinstance(raw_attrs, dict):
            attrs.update(raw_attrs)
        known = {
            self._timestamp_field,
            self._service_field,
            self._level_field,
            self._message_field,
            "id",
            "attrs",
            *_COMMON_TIMESTAMPS,
            *_COMMON_SERVICES,
            *_COMMON_LEVELS,
            *_COMMON_MESSAGES,
            *_COMMON_TRACES,
            "span_id",
            "spanId",
            *_COMMON_HOSTS,
        }
        for key, value in source.items():
            if key not in known:
                attrs.setdefault(str(key), value)
        raw_id = hit.get("_id") or source.get("id")
        return LogEvent(
            id=str(raw_id) if raw_id not in (None, "") else None,
            ts=timestamp,
            service=str(service) if service not in (None, "") else None,
            level=normalize_level(
                str(level_raw) if level_raw not in (None, "") else None
            ),
            message=str(message) if message not in (None, "") else "",
            trace_id=str(trace_id) if trace_id not in (None, "") else None,
            span_id=(
                str(source["span_id"])
                if source.get("span_id") not in (None, "")
                else None
            ),
            host=str(host) if host not in (None, "") else None,
            attrs=attrs,
            raw=json.dumps(source, ensure_ascii=False, default=str),
        )

    async def search(self, query: LogQuery) -> list[LogEvent]:
        """校验时间窗后执行 _search 查询并归一化命中结果。"""
        self._check_window(query)
        body: dict[str, Any] = {
            "size": query.limit,
            "query": self._build_query(query),
            "sort": [
                {
                    self._timestamp_field: {
                        "order": "asc"
                        if query.order == "asc"
                        else "desc"
                    }
                }
            ],
            "track_total_hits": False,
        }
        payload = await self._post(body)
        hits_container = payload.get("hits")
        hit_list = (
            hits_container.get("hits")
            if isinstance(hits_container, dict)
            else None
        )
        if not isinstance(hit_list, list):
            raise RuntimeError("elasticsearch response malformed")
        events: list[LogEvent] = []
        for hit in hit_list:
            if not isinstance(hit, dict):
                continue
            events.append(self._hit_to_event(hit))
        return apply_query(events, query)

    async def aggregate(
        self, query: LogQuery, group_by: list[str]
    ) -> list[Bucket]:
        """使用 composite 聚合按 1~3 个字段分桶计数，按计数倒序返回。"""
        if not group_by or len(group_by) > 3:
            raise ValueError("group_by 需要 1~3 个字段")
        self._check_window(query)
        fields = [_validate_field(field) for field in group_by]
        sources = [
            {f"g{index}": {"terms": {"field": field}}}
            for index, field in enumerate(fields)
        ]
        body = {
            "size": 0,
            "query": self._build_query(query),
            "aggs": {
                "groups": {
                    "composite": {"size": 100, "sources": sources}
                }
            },
        }
        payload = await self._post(body)
        aggs = payload.get("aggregations")
        groups = aggs.get("groups") if isinstance(aggs, dict) else None
        bucket_list = (
            groups.get("buckets") if isinstance(groups, dict) else None
        )
        buckets: list[Bucket] = []
        if not isinstance(bucket_list, list):
            return buckets
        for item in bucket_list:
            if not isinstance(item, dict):
                continue
            key_raw = item.get("key")
            if not isinstance(key_raw, dict):
                continue
            key = {
                field: str(key_raw.get(f"g{index}") or "")
                for index, field in enumerate(fields)
            }
            buckets.append(
                Bucket(key=key, count=int(item.get("doc_count") or 0))
            )
        buckets.sort(key=lambda bucket: bucket.count, reverse=True)
        return buckets

    async def fields(self, service: str | None = None) -> list[FieldInfo]:
        """返回 ES 映射后固定暴露的字段清单。"""
        del service
        return [
            FieldInfo(name=self._timestamp_field, type="datetime"),
            FieldInfo(name=self._service_field),
            FieldInfo(name=self._level_field),
            FieldInfo(name=self._message_field),
            FieldInfo(name="trace_id"),
            FieldInfo(name="host"),
            FieldInfo(name="attrs", type="object"),
        ]

    async def health(self) -> bool:
        """访问集群 _cluster/health 判断 ES 是否可用。"""
        try:
            response = await self._client.get(
                self._health_url, headers=self._headers()
            )
        except (httpx.HTTPError, ValueError):
            return False
        return 200 <= response.status_code < 300

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


__all__ = ["ElasticsearchSource"]
