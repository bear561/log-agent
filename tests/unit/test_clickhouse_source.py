# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_clickhouse_source.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7a ClickHouse 适配器测试：标识符校验、参数化 SQL、过滤翻译、解析、聚合与脱敏
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from logagent.config import Settings
from logagent.models.log import FieldFilter, FieldOp, LogQuery
from logagent.sources import ClickHouseSource, build_registry

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
URL = "http://ch.local/"


def _query(**over) -> LogQuery:
    payload: dict = {
        "services": ["payment-api"],
        "levels": ["ERROR"],
        "keywords": ["timeout"],
        "filters": [
            FieldFilter(field="attrs.region", op=FieldOp.EQ, value="cn"),
            FieldFilter(field="host", op=FieldOp.CONTAINS, value="node"),
        ],
        "start": NOW - timedelta(hours=1),
        "end": NOW,
        "limit": 2,
        "order": "desc",
    }
    payload.update(over)
    return LogQuery(**payload)


def _rows_response() -> httpx.Response:
    rows = [
        {
            "id": "log-1",
            "ts": "2026-12-20 11:55:00.000",
            "service": "payment-api",
            "level": "ERROR",
            "message": "payment timeout",
            "trace_id": "trace-1",
            "host": "node-1",
            "attrs": '{"region": "cn", "code": 500}',
        },
        {
            "id": "log-2",
            "ts": "2026-12-20 11:50:00.000",
            "service": "payment-api",
            "level": "error",
            "message": "plain timeout",
            "trace_id": None,
            "host": "node-2",
            "attrs": "",
        },
    ]
    text = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    return httpx.Response(200, text=text)


def test_clickhouse_identifier_validation():
    for bad in (
        {"database": "default; DROP"},
        {"table": "logs; DROP TABLE x"},
        {"table": "bad-table"},
    ):
        with pytest.raises(ValueError):
            ClickHouseSource("http://ch.local", **bad)
    with pytest.raises(ValueError):
        ClickHouseSource("ftp://ch.local")
    source = ClickHouseSource("http://ch.local")
    for field in ("service; DROP", "attrs.bad-name", "a..b"):
        with pytest.raises(ValueError):
            source._column_expr(field)
    assert source._column_expr("attrs.region") == (
        "JSONExtractString(if(empty(attrs), '{}', attrs), 'region')"
    )
    assert source._column_expr("region") == (
        "JSONExtractString(if(empty(attrs), '{}', attrs), 'region')"
    )


def test_clickhouse_search_parameterized_and_parses_rows():
    source = ClickHouseSource(
        "http://ch.local",
        database="analytics",
        table="logs",
        user="reader",
        password="ch-secret",
        timeout=5,
    )
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(URL).mock(return_value=_rows_response())
        events = asyncio.run(source.search(_query()))
    assert len(events) == 2
    first = events[0]
    assert first.id == "log-1"
    assert first.ts == datetime(2026, 12, 20, 11, 55, tzinfo=UTC)
    assert first.service == "payment-api" and first.level == "error"
    assert first.message == "payment timeout"
    assert first.trace_id == "trace-1" and first.host == "node-1"
    assert first.attrs == {"region": "cn", "code": 500}
    assert events[1].trace_id is None and events[1].attrs == {}
    assert events[1].message == "plain timeout"

    request = route.calls[0].request
    assert request.headers["X-ClickHouse-User"] == "reader"
    assert request.headers["X-ClickHouse-Key"] == "ch-secret"
    params = request.url.params
    assert params["database"] == "analytics"
    assert params["default_format"] == "JSONEachRow"
    assert params["param_s0"] == "payment-api"
    assert params["param_l0"] == "error"
    assert params["param_k0"] == "timeout"
    assert params["param_f0_v"] == "cn"
    assert params["param_f1_v"] == "node"
    assert params["param_p_limit"] == "2"
    assert params["param_p_start"] == (NOW - timedelta(hours=1)).isoformat()
    assert params["param_p_end"] == NOW.isoformat()

    sql = request.content.decode("utf-8")
    assert "FROM analytics.logs" in sql
    assert "ORDER BY ts DESC LIMIT {p_limit:UInt32}" in sql
    assert "service IN ({s0:String})" in sql
    assert "level IN ({l0:String})" in sql
    assert (
        "positionCaseInsensitive(concat(message, ' ', coalesce(attrs, '')), "
        "{k0:String}) > 0"
    ) in sql
    assert (
        "lower(JSONExtractString(if(empty(attrs), '{}', attrs), 'region')) "
        "= lower({f0_v:String})"
    ) in sql
    assert "positionCaseInsensitive(host, {f1_v:String}) > 0" in sql
    assert "payment-api" not in sql
    assert "timeout" not in sql
    assert "ch-secret" not in sql


def test_clickhouse_filter_translation_variants():
    source = ClickHouseSource("http://ch.local")
    query = _query(
        services=[],
        levels=[],
        keywords=[],
        filters=[
            FieldFilter(field="service", op=FieldOp.NE, value="order-api"),
            FieldFilter(field="message", op=FieldOp.PREFIX, value="pay"),
            FieldFilter(field="level", op=FieldOp.IN, value=["error", "warn"]),
            FieldFilter(field="attrs.latency", op=FieldOp.RANGE, value=[100, 500]),
            FieldFilter(field="host", op=FieldOp.EQ, value=None),
        ],
        order="asc",
        limit=5,
    )
    where, params = source._build_where(query)
    assert "lower(service) != lower({f0_v:String})" in where
    assert "startsWith(lower(message), lower({f1_v:String}))" in where
    assert "lower(level) IN (lower({f2_0:String}), lower({f2_1:String}))" in where
    assert "JSONExtractString(if(empty(attrs), '{}', attrs), 'latency') >= {f3_lo:String}" in where
    assert "<= {f3_hi:String}" in where
    assert "host IS NULL" in where
    assert params["f0_v"] == "order-api"
    assert params["f2_1"] == "warn"
    assert params["f3_lo"] == "100" and params["f3_hi"] == "500"

    with pytest.raises(ValueError, match="IN"):
        source._build_where(
            _query(
                services=[],
                levels=[],
                keywords=[],
                filters=[FieldFilter(field="level", op=FieldOp.IN, value="error")],
            )
        )
    with pytest.raises(ValueError, match="RANGE"):
        source._build_where(
            _query(
                services=[],
                levels=[],
                keywords=[],
                filters=[
                    FieldFilter(field="level", op=FieldOp.RANGE, value=[1])
                ],
            )
        )


def test_clickhouse_aggregate_order_fields_health_and_errors():
    source = ClickHouseSource("http://ch.local", password="secret-pass")
    agg_text = "\n".join(
        [
            json.dumps({"g0": "payment-api", "c": 2}),
            json.dumps({"g0": "order-api", "c": 1}),
        ]
    )
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(URL).mock(
            return_value=httpx.Response(200, text=agg_text)
        )
        buckets = asyncio.run(
            source.aggregate(_query(order="asc"), ["service"])
        )
    assert [(item.key, item.count) for item in buckets] == [
        ({"service": "payment-api"}, 2),
        ({"service": "order-api"}, 1),
    ]
    sql = route.calls[0].request.content.decode("utf-8")
    assert "SELECT service AS g0, count() AS c FROM default.logs" in sql
    assert "GROUP BY g0 ORDER BY c DESC LIMIT 100" in sql

    with pytest.raises(ValueError):
        asyncio.run(source.aggregate(_query(), []))
    with pytest.raises(ValueError):
        asyncio.run(source.aggregate(_query(), ["a", "b", "c", "d"]))

    fields = asyncio.run(source.fields())
    assert {item.name for item in fields} >= {"ts", "service", "level", "message"}

    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(500))
        with pytest.raises(RuntimeError, match="HTTP 500"):
            asyncio.run(source.search(_query()))
    with respx.mock:
        respx.post(URL).mock(
            side_effect=httpx.ReadTimeout("secret-pass timeout")
        )
        with pytest.raises(RuntimeError) as exc:
            asyncio.run(source.search(_query()))
        assert "secret-pass" not in str(exc.value)
        assert "ReadTimeout" in str(exc.value)
    with respx.mock:
        respx.post(URL).mock(
            return_value=httpx.Response(200, text="{not-json")
        )
        with pytest.raises(RuntimeError, match="malformed"):
            asyncio.run(source.search(_query()))
    with respx.mock:
        respx.post(URL).mock(
            return_value=httpx.Response(
                200, text=json.dumps({"id": "x", "ts": "bad"})
            )
        )
        with pytest.raises(RuntimeError, match="timestamp"):
            asyncio.run(source.search(_query()))

    with pytest.raises(ValueError, match="时间窗"):
        asyncio.run(
            source.search(_query(start=NOW - timedelta(days=30)))
        )

    with respx.mock:
        respx.get("http://ch.local/ping").mock(
            return_value=httpx.Response(200, text="Ok.\n")
        )
        assert asyncio.run(source.health()) is True
    with respx.mock:
        respx.get("http://ch.local/ping").mock(
            return_value=httpx.Response(200, text="fail")
        )
        assert asyncio.run(source.health()) is False
    with respx.mock:
        respx.get("http://ch.local/ping").mock(
            side_effect=httpx.ConnectError("down")
        )
        assert asyncio.run(source.health()) is False


def test_clickhouse_build_registry_enabled_only_when_configured():
    default = Settings(_env_file=None, fake_source_enabled=False)
    assert "clickhouse" not in build_registry(default).names()
    enabled = Settings(
        _env_file=None,
        fake_source_enabled=False,
        clickhouse_url="http://ch.local",
    )
    registry = build_registry(enabled)
    assert registry.names() == ["clickhouse"]
    assert isinstance(registry.get("clickhouse"), ClickHouseSource)
