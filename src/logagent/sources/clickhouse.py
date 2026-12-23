# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/clickhouse.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7a ClickHouse 日志源适配器：内部 DSL 翻译参数化只读 SQL（HTTP JSONEachRow）
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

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
from logagent.utils.time import ensure_utc

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
_FIELD_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"
)
_COLUMNS: dict[str, str] = {
    "id": "id",
    "ts": "ts",
    "service": "service",
    "level": "level",
    "message": "message",
    "trace_id": "trace_id",
    "host": "host",
}


def _validate_identifier(value: str, label: str) -> str:
    """校验 ClickHouse 标识符（库/表/字段名）仅含安全字符。"""
    if not isinstance(value, str) or not _IDENT_RE.match(value):
        raise ValueError(f"invalid clickhouse {label}")
    return value


def _parse_attrs(value: object) -> dict[str, Any]:
    """把 attrs 列（JSON 字符串或 dict）解析为字典，非法内容返回空字典。"""
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _parse_timestamp(value: object) -> datetime:
    """解析 ClickHouse 返回的时间戳（秒/毫秒/ISO8601），无法解析时抛错。"""
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e11:
            seconds /= 1000.0
        return datetime.fromtimestamp(seconds, tz=UTC)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        elif " " in text and "T" not in text:
            text = text.replace(" ", "T", 1)
        try:
            return ensure_utc(datetime.fromisoformat(text))
        except ValueError:
            pass
    raise RuntimeError("clickhouse row has invalid timestamp")


class ClickHouseSource(LogSource):
    """ClickHouse HTTP 接口适配器（只读；标识符白名单 + 参数化 SQL）。"""

    def __init__(
        self,
        base_url: str,
        *,
        name: str = "clickhouse",
        database: str = "default",
        table: str = "logs",
        user: str | None = None,
        password: str | None = None,
        timeout: float = 10.0,
        max_range_hours: int = 168,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        cleaned = base_url.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError(
                "clickhouse base_url 必须以 http:// 或 https:// 开头"
            )
        self._database = _validate_identifier(database, "database")
        if not _TABLE_RE.match(table):
            raise ValueError("invalid clickhouse table")
        self._table = table if "." in table else f"{self._database}.{table}"
        self.name = name
        self._base_url = cleaned
        self._url = f"{cleaned}/"
        self._ping_url = f"{cleaned}/ping"
        self._user = user
        self._password = password
        self._timeout = timeout
        self._max_range_hours = max(1, int(max_range_hours))
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None

    def capabilities(self) -> SourceCapabilities:
        """声明 ClickHouse 适配器支持检索、聚合与字段 schema。"""
        return SourceCapabilities(
            search=True,
            aggregate=True,
            tail=False,
            field_schema=True,
            max_range_hours=self._max_range_hours,
        )

    def _check_window(self, query: LogQuery) -> None:
        """校验查询时间窗不超过该源配置的 max_range_hours 上限。"""
        span = (query.end - query.start).total_seconds()
        if span > self._max_range_hours * 3600:
            raise ValueError(
                f"时间窗超过该日志源上限 {self._max_range_hours} 小时"
            )

    def _column_expr(self, field: str) -> str:
        """把内部字段名映射为安全 SQL 表达式，未知字段落到 attrs JSON 提取。"""
        if not isinstance(field, str) or not _FIELD_RE.match(field):
            raise ValueError(f"invalid clickhouse field: {field!r}")
        if field in _COLUMNS:
            return _COLUMNS[field]
        if field.startswith("attrs."):
            keys = field.split(".")[1:]
            if not keys or any(not _IDENT_RE.match(key) for key in keys):
                raise ValueError(f"invalid clickhouse attrs path: {field!r}")
            path = ".".join(keys)
        elif field == "attrs":
            return _ATTRS_JSON
        else:
            if not _IDENT_RE.match(field):
                raise ValueError(f"invalid clickhouse field: {field!r}")
            path = field
        return f"JSONExtractString({_ATTRS_JSON}, '{path}')"

    def _headers(self) -> dict[str, str]:
        """构造 ClickHouse HTTP 认证请求头。"""
        headers = {"Content-Type": "text/plain; charset=utf-8"}
        if self._user:
            headers["X-ClickHouse-User"] = self._user
        if self._password:
            headers["X-ClickHouse-Key"] = self._password
        return headers

    def _build_where(
        self, query: LogQuery
    ) -> tuple[str, dict[str, str]]:
        """由查询 DSL 生成参数化 WHERE 子句及绑定参数。"""
        params: dict[str, str] = {}
        clauses: list[str] = []

        def bind(name: str, value: object) -> str:
            params[name] = str(value)
            return f"{{{name}:String}}"

        start = bind("p_start", ensure_utc(query.start).isoformat())
        end = bind("p_end", ensure_utc(query.end).isoformat())
        clauses.append(
            f"ts >= toDateTime64({start}, 3, 'UTC') "
            f"AND ts <= toDateTime64({end}, 3, 'UTC')"
        )

        if query.services:
            placeholders = [
                bind(f"s{index}", service)
                for index, service in enumerate(query.services)
            ]
            clauses.append(f"service IN ({', '.join(placeholders)})")
        levels = [normalize_level(item) for item in query.levels]
        levels = [item for item in levels if item]
        if levels:
            placeholders = [
                bind(f"l{index}", level)
                for index, level in enumerate(levels)
            ]
            clauses.append(f"level IN ({', '.join(placeholders)})")
        for index, keyword in enumerate(query.keywords):
            if not keyword:
                continue
            placeholder = bind(f"k{index}", keyword)
            clauses.append(
                "positionCaseInsensitive("
                f"concat(message, ' ', coalesce(attrs, '')), {placeholder}) > 0"
            )
        for index, flt in enumerate(query.filters):
            clauses.append(self._filter_clause(flt, index, bind))
        return " AND ".join(clauses), params

    def _filter_clause(
        self, flt: FieldFilter, index: int, bind: Any
    ) -> str:
        """把单个字段过滤条件翻译为参数化 SQL 片段。"""
        expr = self._column_expr(flt.field)
        prefix = f"f{index}"
        value = flt.value
        if flt.op is FieldOp.EQ:
            if value is None:
                return f"{expr} IS NULL"
            param = bind(f"{prefix}_v", value)
            return f"lower({expr}) = lower({param})"
        if flt.op is FieldOp.NE:
            if value is None:
                return f"{expr} IS NOT NULL"
            param = bind(f"{prefix}_v", value)
            return f"lower({expr}) != lower({param})"
        if flt.op is FieldOp.CONTAINS:
            param = bind(f"{prefix}_v", value if value is not None else "")
            return f"positionCaseInsensitive({expr}, {param}) > 0"
        if flt.op is FieldOp.PREFIX:
            param = bind(f"{prefix}_v", value if value is not None else "")
            return f"startsWith(lower({expr}), lower({param}))"
        if flt.op is FieldOp.IN:
            if not isinstance(value, (list, tuple, set)):
                raise ValueError("IN filter requires a list value")
            items = list(value)
            if not items:
                return "1 = 0"
            placeholders = [
                bind(f"{prefix}_{item_index}", item)
                for item_index, item in enumerate(items)
            ]
            lowered = ", ".join(f"lower({item})" for item in placeholders)
            return f"lower({expr}) IN ({lowered})"
        if flt.op is FieldOp.RANGE:
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError("RANGE filter requires a [low, high] value")
            low = bind(f"{prefix}_lo", value[0])
            high = bind(f"{prefix}_hi", value[1])
            return f"{expr} >= {low} AND {expr} <= {high}"
        return "1 = 0"

    async def _execute(self, sql: str, params: dict[str, str]) -> str:
        """通过 HTTP 执行只读 SQL 并返回 JSONEachRow 原始文本。"""
        query_params = {
            "database": self._database,
            "default_format": "JSONEachRow",
            **{f"param_{key}": value for key, value in params.items()},
        }
        try:
            response = await self._client.post(
                self._url,
                params=query_params,
                content=sql.encode("utf-8"),
                headers=self._headers(),
            )
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError(
                f"clickhouse request failed: {type(exc).__name__}"
            ) from None
        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"clickhouse query failed: HTTP {response.status_code}"
            )
        return response.text

    async def search(self, query: LogQuery) -> list[LogEvent]:
        """校验时间窗后执行参数化查询，并把每行 JSON 转为 LogEvent。"""
        self._check_window(query)
        where, params = self._build_where(query)
        params["p_limit"] = str(query.limit)
        order = "ASC" if query.order == "asc" else "DESC"
        sql = (
            "SELECT id, ts, service, level, message, trace_id, host, attrs "
            f"FROM {self._table} WHERE {where} ORDER BY ts {order} "
            "LIMIT {p_limit:UInt32}"
        )
        body = await self._execute(sql, params)
        events: list[LogEvent] = []
        for line in body.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                raise RuntimeError("clickhouse response malformed") from None
            if not isinstance(row, dict):
                continue
            raw_id = row.get("id")
            events.append(
                LogEvent(
                    id=str(raw_id) if raw_id not in (None, "") else None,
                    ts=_parse_timestamp(row.get("ts")),
                    service=(
                        str(row["service"])
                        if row.get("service") not in (None, "")
                        else None
                    ),
                    level=normalize_level(
                        str(row["level"])
                        if row.get("level") not in (None, "")
                        else None
                    ),
                    message=str(row.get("message") or ""),
                    trace_id=(
                        str(row["trace_id"])
                        if row.get("trace_id") not in (None, "")
                        else None
                    ),
                    host=(
                        str(row["host"])
                        if row.get("host") not in (None, "")
                        else None
                    ),
                    attrs=_parse_attrs(row.get("attrs")),
                    raw=line,
                )
            )
        return events

    async def aggregate(
        self, query: LogQuery, group_by: list[str]
    ) -> list[Bucket]:
        """按 1~3 个字段执行 GROUP BY 计数并返回前 100 组桶。"""
        if not group_by or len(group_by) > 3:
            raise ValueError("group_by 需要 1~3 个字段")
        self._check_window(query)
        where, params = self._build_where(query)
        exprs = [self._column_expr(field) for field in group_by]
        aliases = [f"g{index}" for index in range(len(exprs))]
        select_parts = [
            f"{expr} AS {alias}"
            for expr, alias in zip(exprs, aliases, strict=True)
        ]
        select_parts.append("count() AS c")
        group_clause = ", ".join(aliases)
        sql = (
            f"SELECT {', '.join(select_parts)} FROM {self._table} "
            f"WHERE {where} GROUP BY {group_clause} "
            "ORDER BY c DESC LIMIT 100"
        )
        body = await self._execute(sql, params)
        buckets: list[Bucket] = []
        for line in body.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                raise RuntimeError("clickhouse response malformed") from None
            if not isinstance(row, dict):
                continue
            key = {
                field: str(row.get(alias) or "")
                for field, alias in zip(group_by, aliases, strict=True)
            }
            buckets.append(Bucket(key=key, count=int(row.get("c") or 0)))
        return buckets

    async def fields(self, service: str | None = None) -> list[FieldInfo]:
        """返回 ClickHouse 映射后固定暴露的字段清单。"""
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
        """访问 /ping 判断 ClickHouse 是否可用（要求返回 ok.）。"""
        try:
            response = await self._client.get(
                self._ping_url, headers=self._headers()
            )
        except (httpx.HTTPError, ValueError):
            return False
        return (
            200 <= response.status_code < 300
            and response.text.strip().lower() == "ok."
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


_ATTRS_JSON = "if(empty(attrs), '{}', attrs)"

__all__ = ["ClickHouseSource"]
