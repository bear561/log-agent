# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_elasticsearch_source.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7b ES/OpenSearch 适配器测试：DSL 构造、认证、解析、过滤、聚合与脱敏
"""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from logagent.config import Settings
from logagent.models.log import FieldFilter, FieldOp, LogQuery
from logagent.sources import ElasticsearchSource, build_registry

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
URL = "http://es.local/logs/_search"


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


def _response() -> dict:
    return {
        "hits": {
            "hits": [
                {
                    "_id": "es-1",
                    "_source": {
                        "@timestamp": "2026-12-20T11:55:00Z",
                        "service": "payment-api",
                        "level": "ERROR",
                        "message": "payment timeout e1",
                        "trace_id": "trace-1",
                        "host": "node-1",
                        "attrs": {"region": "cn"},
                        "code": 500,
                    },
                },
                {
                    "_id": "es-2",
                    "_source": {
                        "@timestamp": "2026-12-20T11:50:00Z",
                        "service": "payment-api",
                        "level": "error",
                        "message": "payment timeout e2",
                        "host": "node-2",
                        "region": "cn",
                    },
                },
                {
                    "_id": "es-3",
                    "_source": {
                        "@timestamp": "2026-12-20T11:58:00Z",
                        "service": "payment-api",
                        "level": "error",
                        "message": "payment slow",
                        "host": "node-3",
                        "region": "cn",
                    },
                },
            ]
        }
    }


def test_elasticsearch_search_dsl_parsing_and_filters():
    source = ElasticsearchSource(
        "http://es.local",
        index="logs",
        api_key="es-secret-key",
        timeout=5,
    )
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(URL).mock(
            return_value=httpx.Response(200, json=_response())
        )
        events = asyncio.run(source.search(_query()))
    assert len(events) == 2
    first = events[0]
    assert first.id == "es-1"
    assert first.ts == datetime(2026, 12, 20, 11, 55, tzinfo=UTC)
    assert first.service == "payment-api" and first.level == "error"
    assert first.message == "payment timeout e1"
    assert first.trace_id == "trace-1" and first.host == "node-1"
    assert first.attrs["region"] == "cn" and first.attrs["code"] == 500
    assert events[1].id == "es-2"
    assert events[1].attrs["region"] == "cn"
    assert "es-3" not in {event.id for event in events}

    request = route.calls[0].request
    assert request.headers["Authorization"] == "ApiKey es-secret-key"
    body = json.loads(request.content)
    assert body["size"] == 2
    assert body["sort"] == [{"@timestamp": {"order": "desc"}}]
    assert body["track_total_hits"] is False
    filters = body["query"]["bool"]["filter"]
    assert filters[0] == {
        "range": {
            "@timestamp": {
                "gte": (NOW - timedelta(hours=1)).isoformat(),
                "lte": NOW.isoformat(),
            }
        }
    }
    assert {"terms": {"service": ["payment-api"]}} in filters
    assert {"terms": {"level": ["error"]}} in filters
    assert {
        "term": {"attrs.region": "cn"}
    } in filters
    assert {
        "wildcard": {
            "host": {"value": "*node*", "case_insensitive": True}
        }
    } in filters
    assert {
        "wildcard": {
            "message": {
                "value": "*timeout*",
                "case_insensitive": True,
            }
        }
    } in filters
    assert "es-secret-key" not in request.content.decode()


def test_elasticsearch_basic_auth_and_filter_variants():
    source = ElasticsearchSource(
        "http://es.local",
        index="logs-*",
        user="reader",
        password="pw",
    )
    assert source._headers()["Authorization"] == (
        "Basic " + base64.b64encode(b"reader:pw").decode()
    )
    filters = [
        FieldFilter(field="service", op=FieldOp.NE, value="order-api"),
        FieldFilter(field="message", op=FieldOp.PREFIX, value="pay"),
        FieldFilter(field="level", op=FieldOp.IN, value=["error", "warn"]),
        FieldFilter(field="attrs.latency", op=FieldOp.RANGE, value=[10, 99]),
        FieldFilter(field="host", op=FieldOp.IN, value=[]),
    ]
    clauses = [source._filter_clause(flt) for flt in filters]
    assert clauses[0] == {
        "bool": {"must_not": [{"term": {"service": "order-api"}}]}
    }
    assert clauses[1]["wildcard"]["message"]["value"] == "pay*"
    assert clauses[2] == {"terms": {"level": ["error", "warn"]}}
    assert clauses[3] == {"range": {"attrs.latency": {"gte": 10, "lte": 99}}}
    assert clauses[4] == {"match_none": {}}

    with pytest.raises(ValueError, match="IN"):
        source._filter_clause(
            FieldFilter(field="level", op=FieldOp.IN, value="error")
        )
    with pytest.raises(ValueError, match="RANGE"):
        source._filter_clause(
            FieldFilter(field="level", op=FieldOp.RANGE, value=[1])
        )
    with pytest.raises(ValueError, match="field"):
        source._filter_clause(
            FieldFilter(field="bad field!", op=FieldOp.EQ, value="x")
        )
    for bad in (
        {"index": "bad index"},
        {"timestamp_field": "bad field"},
        {"service_field": "x;DROP"},
    ):
        with pytest.raises(ValueError):
            ElasticsearchSource("http://es.local", **bad)
    with pytest.raises(ValueError):
        ElasticsearchSource("ftp://es.local")


def test_elasticsearch_aggregate_fields_health_errors_and_window():
    source = ElasticsearchSource("http://es.local", index="logs")
    response = {
        "aggregations": {
            "groups": {
                "buckets": [
                    {"key": {"g0": "payment-api"}, "doc_count": 2},
                    {"key": {"g0": "order-api"}, "doc_count": 1},
                ]
            }
        }
    }
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(URL).mock(
            return_value=httpx.Response(200, json=response)
        )
        buckets = asyncio.run(
            source.aggregate(_query(order="asc"), ["service"])
        )
    assert [(item.key, item.count) for item in buckets] == [
        ({"service": "payment-api"}, 2),
        ({"service": "order-api"}, 1),
    ]
    body = json.loads(route.calls[0].request.content)
    assert body["size"] == 0
    composite = body["aggs"]["groups"]["composite"]
    assert composite["sources"] == [
        {"g0": {"terms": {"field": "service"}}}
    ]
    assert composite["size"] == 100
    assert "sort" not in body

    with pytest.raises(ValueError):
        asyncio.run(source.aggregate(_query(), []))
    with pytest.raises(ValueError):
        asyncio.run(source.aggregate(_query(), ["a", "b", "c", "d"]))

    fields = asyncio.run(source.fields())
    assert {item.name for item in fields} >= {
        "@timestamp",
        "service",
        "level",
        "message",
        "attrs",
    }

    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(500))
        with pytest.raises(RuntimeError, match="HTTP 500"):
            asyncio.run(source.search(_query()))
    with respx.mock:
        respx.post(URL).mock(
            side_effect=httpx.ConnectTimeout("api-key-secret timeout")
        )
        with pytest.raises(RuntimeError) as exc:
            asyncio.run(source.search(_query()))
        assert "api-key-secret" not in str(exc.value)
        assert "ConnectTimeout" in str(exc.value)
    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(200, text="oops"))
        with pytest.raises(RuntimeError, match="malformed"):
            asyncio.run(source.search(_query()))
    with respx.mock:
        respx.post(URL).mock(
            return_value=httpx.Response(
                200,
                json={"hits": {"hits": [{"_id": "x", "_source": {"message": "x"}}]}},
            )
        )
        with pytest.raises(RuntimeError, match="timestamp"):
            asyncio.run(source.search(_query()))
    with pytest.raises(ValueError, match="时间窗"):
        asyncio.run(
            source.search(_query(start=NOW - timedelta(days=30)))
        )

    with respx.mock:
        respx.get("http://es.local/_cluster/health").mock(
            return_value=httpx.Response(200, json={"status": "green"})
        )
        assert asyncio.run(source.health()) is True
    with respx.mock:
        respx.get("http://es.local/_cluster/health").mock(
            return_value=httpx.Response(503)
        )
        assert asyncio.run(source.health()) is False
    with respx.mock:
        respx.get("http://es.local/_cluster/health").mock(
            side_effect=httpx.ConnectError("down")
        )
        assert asyncio.run(source.health()) is False


def test_elasticsearch_registry_enabled_only_when_configured():
    default = Settings(_env_file=None, fake_source_enabled=False)
    assert "elasticsearch" not in build_registry(default).names()
    enabled = Settings(
        _env_file=None,
        fake_source_enabled=False,
        elasticsearch_url="http://es.local",
        elasticsearch_index="logs-*",
    )
    registry = build_registry(enabled)
    assert registry.names() == ["elasticsearch"]
    assert isinstance(registry.get("elasticsearch"), ElasticsearchSource)
