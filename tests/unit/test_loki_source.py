# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_loki_source.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7a Loki 适配器测试：LogQL 构造、请求参数、解析、过滤/聚合、健康与脱敏
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from logagent.config import Settings
from logagent.models.log import FieldFilter, FieldOp, LogQuery
from logagent.sources import LokiSource, build_registry

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
URL = "http://loki.local/loki/api/v1/query_range"


def _query(**over) -> LogQuery:
    payload: dict = {
        "services": ["payment-api", "order-api"],
        "levels": ["ERROR"],
        "keywords": ["timeout"],
        "start": NOW - timedelta(hours=1),
        "end": NOW,
        "limit": 2,
        "order": "desc",
    }
    payload.update(over)
    return LogQuery(**payload)


def _response() -> dict:
    return {
        "status": "success",
        "data": {
            "resultType": "streams",
            "result": [
                {
                    "stream": {
                        "service": "payment-api",
                        "level": "ERROR",
                        "host": "node-1",
                        "region": "cn",
                        "trace_id": "trace-1",
                    },
                    "values": [
                        [
                            str(int((NOW - timedelta(minutes=1)).timestamp() * 1e9)),
                            json.dumps(
                                {
                                    "message": "payment timeout",
                                    "attrs": {"code": 500},
                                }
                            ),
                        ],
                        [
                            str(int((NOW - timedelta(minutes=2)).timestamp() * 1e9)),
                            "plain timeout log",
                        ],
                    ],
                },
                {
                    "stream": {"service": "order-api", "level": "warn"},
                    "values": [
                        [
                            str(int((NOW - timedelta(minutes=1)).timestamp() * 1e9)),
                            "slow order timeout",
                        ]
                    ],
                },
            ],
        },
    }


def test_loki_logql_built_from_dsl_and_escaped():
    source = LokiSource("http://loki.local/", tenant_id="t1", token="tok")
    logql = source.build_logql(_query())
    assert logql.startswith('{service=~"payment-api|order-api"')
    assert 'level=~"error"' in logql
    assert '|~ "(?i)timeout"' in logql
    no_service = source.build_logql(
        LogQuery(
            start=NOW - timedelta(minutes=5),
            end=NOW,
            keywords=['a"b', "x.y"],
        )
    )
    assert 'service=~".+"' in no_service
    assert '\\"' in no_service
    assert "x\\\\.y" in no_service
    with pytest.raises(ValueError):
        LokiSource("ftp://loki.local")


def test_loki_search_request_parsing_filtering_and_redaction():
    source = LokiSource(
        "http://loki.local",
        tenant_id="tenant-a",
        token="secret-loki-token",
        timeout=5,
    )
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(URL).mock(
            return_value=httpx.Response(200, json=_response())
        )
        events = asyncio.run(source.search(_query()))
    assert len(events) == 2
    assert [event.message for event in events] == [
        "payment timeout",
        "plain timeout log",
    ]
    first = events[0]
    assert first.ts == NOW - timedelta(minutes=1)
    assert first.service == "payment-api"
    assert first.level == "error"
    assert first.host == "node-1"
    assert first.trace_id == "trace-1"
    assert first.attrs["region"] == "cn"
    assert first.attrs["code"] == 500
    assert first.raw and "message" in first.raw
    assert first.id and first.id.startswith("loki:")
    assert events[1].attrs["region"] == "cn"

    request = route.calls[0].request
    assert request.headers["x-scope-orgid"] == "tenant-a"
    assert request.headers["authorization"] == "Bearer secret-loki-token"
    form = parse_qs(request.content.decode())
    assert form["direction"] == ["backward"]
    assert form["limit"] == ["200"]
    assert form["start"] == [str(int((NOW - timedelta(hours=1)).timestamp() * 1e9))]
    assert form["end"] == [str(int(NOW.timestamp() * 1e9))]
    assert "service=~" in form["query"][0]


def test_loki_ascending_aggregate_fields_health_and_errors():
    source = LokiSource("http://loki.local", max_range_hours=2)
    ts1 = str(int((NOW - timedelta(minutes=1)).timestamp() * 1e9))
    ts2 = str(int((NOW - timedelta(minutes=2)).timestamp() * 1e9))
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "result": [
                            {
                                "stream": {
                                    "service": "payment-api",
                                    "level": "error",
                                },
                                "values": [
                                    [ts1, "e1 timeout"],
                                    [ts2, "e2 timeout"],
                                ],
                            }
                        ]
                    },
                },
            )
        )
        agg_query = _query(order="asc", limit=100)
        buckets = asyncio.run(source.aggregate(agg_query, ["service"]))
    assert [(item.key, item.count) for item in buckets] == [
        ({"service": "payment-api"}, 2)
    ]
    form = parse_qs(route.calls[0].request.content.decode())
    assert form["direction"] == ["forward"]
    assert form["limit"] == ["5000"]

    fields = asyncio.run(source.fields())
    assert {item.name for item in fields} >= {
        "ts",
        "service",
        "level",
        "message",
        "trace_id",
        "host",
        "attrs",
    }

    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(503))
        with pytest.raises(RuntimeError, match="HTTP 503"):
            asyncio.run(source.search(_query()))
    with respx.mock:
        respx.post(URL).mock(
            side_effect=httpx.ConnectTimeout("secret-loki-token timeout")
        )
        with pytest.raises(RuntimeError) as exc:
            asyncio.run(source.search(_query()))
        assert "secret-loki-token" not in str(exc.value)
        assert "ConnectTimeout" in str(exc.value)
    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(200, text="not-json"))
        with pytest.raises(RuntimeError, match="malformed"):
            asyncio.run(source.search(_query()))

    with pytest.raises(ValueError, match="时间窗"):
        asyncio.run(source.search(_query(start=NOW - timedelta(hours=3))))

    with respx.mock:
        respx.get("http://loki.local/ready").mock(
            return_value=httpx.Response(200, text="ready")
        )
        assert asyncio.run(source.health()) is True
    with respx.mock:
        respx.get("http://loki.local/ready").mock(
            return_value=httpx.Response(503)
        )
        assert asyncio.run(source.health()) is False
    with respx.mock:
        respx.get("http://loki.local/ready").mock(
            side_effect=httpx.ConnectError("down")
        )
        assert asyncio.run(source.health()) is False


def test_loki_filter_semantics_after_fetch():
    source = LokiSource("http://loki.local")
    response = {
        "status": "success",
        "data": {
            "result": [
                {
                    "stream": {
                        "service": "payment-api",
                        "level": "error",
                        "region": "cn",
                    },
                    "values": [
                        [
                            str(int((NOW - timedelta(minutes=1)).timestamp() * 1e9)),
                            "timeout cn",
                        ],
                    ],
                }
            ]
        },
    }
    query = _query(
        services=["payment-api"],
        filters=[
            FieldFilter(field="attrs.region", op=FieldOp.EQ, value="cn")
        ],
    )
    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(200, json=response))
        events = asyncio.run(source.search(query))
    assert len(events) == 1


def test_build_registry_enables_loki_only_when_configured():
    default = Settings(_env_file=None, fake_source_enabled=False)
    assert build_registry(default).names() == []
    enabled = Settings(
        _env_file=None,
        fake_source_enabled=False,
        loki_base_url="http://loki.local",
    )
    registry = build_registry(enabled)
    assert registry.names() == ["loki"]
    assert isinstance(registry.get("loki"), LokiSource)
