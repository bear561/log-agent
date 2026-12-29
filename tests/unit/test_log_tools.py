# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_log_tools.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 日志工具测试：参数校验、窗口、聚合与证据 ID
"""

from datetime import UTC, datetime

import pytest

from logagent.config import Settings
from logagent.sources.fake import FakeSource
from logagent.sources.registry import SourceRegistry
from logagent.tools.base import ToolContext, ToolRegistry
from logagent.tools.log_tools import (
    UNTRUSTED_CLOSE,
    UNTRUSTED_OPEN,
    build_log_tools,
)

NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def ctx() -> ToolContext:
    settings = Settings(_env_file=None, environment="test")
    registry = SourceRegistry([FakeSource(now=NOW)])
    return ToolContext(
        tenant_id="t1", registry=registry, settings=settings, now=lambda: NOW
    )


@pytest.fixture
def tools(ctx) -> ToolRegistry:
    return ToolRegistry(build_log_tools())


async def test_search_window(tools, ctx):
    result = await tools.execute(
        "log_search",
        {
            "services": ["payment-api"],
            "levels": ["error"],
            "start": "2h",
            "end": "now",
            "limit": 10,
        },
        ctx,
    )
    assert result.ok
    assert result.evidence
    assert all(item.id.startswith("ev-") for item in result.evidence)
    assert all(item.kind.value == "log" for item in result.evidence)
    assert UNTRUSTED_OPEN in result.content and UNTRUSTED_CLOSE in result.content
    assert result.evidence[0].query is not None


async def test_search_long_stack_evidence_keeps_app_frames():
    from logagent.models.log import LogEvent

    framework = "\n".join(
        f"\tat org.springframework.data.redis.Frame{index}.call(Frame.java:{index})"
        for index in range(25)
    )
    message = (
        "2026-12-24T10:47:16Z ERROR RedisSystemException: Error in execution\n"
        f"{framework}\n"
        "\tat com.zhiwei.service.impl.VoucherOrderServiceImpl."
        "seckillVoucher(VoucherOrderServiceImpl.java:285)\n"
        "\tat com.zhiwei.agent.controller.AgentOrderController."
        "confirm(AgentOrderController.java:49)\n"
        "Caused by: io.lettuce.core.RedisCommandExecutionException: "
        "ERR user_script:19: attempt to compare nil with number\n"
    )
    event = LogEvent(
        id="stack-1",
        ts=NOW,
        service="payment-api",
        level="error",
        message=message,
    )
    settings = Settings(_env_file=None, environment="test")
    context = ToolContext(
        tenant_id="t1",
        registry=SourceRegistry([FakeSource(events=[event], now=NOW)]),
        settings=settings,
        now=lambda: NOW,
    )
    registry = ToolRegistry(build_log_tools())
    result = await registry.execute(
        "log_search",
        {
            "services": ["payment-api"],
            "levels": ["error"],
            "start": "1h",
            "end": "now",
            "limit": 10,
        },
        context,
    )
    assert result.ok and result.evidence
    excerpt = result.evidence[0].excerpt
    assert len(excerpt) <= 2000
    assert "VoucherOrderServiceImpl.seckillVoucher" in excerpt
    assert "AgentOrderController.confirm" in excerpt
    assert "ERR user_script:19" in excerpt


async def test_search_invalid_window(tools, ctx):
    result = await tools.execute(
        "log_search", {"start": "now", "end": "2h"}, ctx
    )
    assert not result.ok
    assert "start 必须早于 end" in result.content


async def test_search_unknown_source(tools, ctx):
    result = await tools.execute(
        "log_search", {"source": "nope", "start": "2h"}, ctx
    )
    assert not result.ok
    assert "未知日志源" in result.content


async def test_search_invalid_args_rejected(tools, ctx):
    result = await tools.execute(
        "log_search", {"start": "2h", "limit": 9999}, ctx
    )
    assert not result.ok
    assert "工具参数非法" in result.content


async def test_aggregate(tools, ctx):
    result = await tools.execute(
        "log_aggregate",
        {"source": "fake", "group_by": ["level"], "start": "24h"},
        ctx,
    )
    assert result.ok
    assert result.evidence
    assert "->" in result.content


async def test_log_tools_enforce_service_source_scope():
    settings = Settings(_env_file=None, environment="test")
    registry = SourceRegistry(
        [
            FakeSource(now=NOW, name="fake"),
            FakeSource(now=NOW, name="service-a"),
            FakeSource(now=NOW, name="service-b"),
        ],
        service_router=lambda tenant, service: (
            ["service-a"] if service == "payment-api" else None
        ),
    )
    scoped = ToolContext(
        tenant_id="t1",
        registry=registry,
        settings=settings,
        now=lambda: NOW,
        service="payment-api",
    )
    tools = ToolRegistry(build_log_tools())

    listed = await tools.execute("list_log_sources", {}, scoped)
    assert listed.ok
    assert "service-a:" in listed.content
    assert "service-b:" not in listed.content
    assert "fake:" not in listed.content

    searched = await tools.execute(
        "log_search",
        {
            "services": ["payment-api"],
            "levels": ["error"],
            "start": "2h",
            "limit": 10,
        },
        scoped,
    )
    assert searched.ok and searched.evidence
    assert all(item.source == "service-a" for item in searched.evidence)

    for tool_name, payload in (
        ("log_search", {"source": "fake", "start": "2h"}),
        (
            "log_aggregate",
            {"source": "fake", "group_by": ["level"], "start": "2h"},
        ),
        ("log_fields", {"source": "service-b"}),
    ):
        blocked = await tools.execute(tool_name, payload, scoped)
        assert not blocked.ok
        assert "不在当前服务可用范围" in blocked.content

    allowed_agg = await tools.execute(
        "log_aggregate",
        {"source": "service-a", "group_by": ["level"], "start": "24h"},
        scoped,
    )
    assert allowed_agg.ok and allowed_agg.evidence
    assert all(item.source == "service-a" for item in allowed_agg.evidence)


async def test_log_tools_support_multiple_selected_services():
    settings = Settings(_env_file=None, environment="test")
    registry = SourceRegistry(
        [
            FakeSource(now=NOW, name="fake"),
            FakeSource(now=NOW, name="service-a"),
            FakeSource(now=NOW, name="service-b"),
        ],
        service_router=lambda tenant, service: {
            "payment-api": ["service-a"],
            "order-api": ["service-b"],
        }.get(service),
    )
    scoped = ToolContext(
        tenant_id="t1",
        registry=registry,
        settings=settings,
        now=lambda: NOW,
        services=["payment-api", "order-api"],
    )
    tools = ToolRegistry(build_log_tools())

    listed = await tools.execute("list_log_sources", {}, scoped)
    assert listed.ok
    assert "service-a:" in listed.content
    assert "service-b:" in listed.content
    assert "fake:" not in listed.content

    searched = await tools.execute(
        "log_search",
        {"start": "2h", "limit": 50},
        scoped,
    )
    assert searched.ok and searched.evidence
    assert {item.source for item in searched.evidence} == {
        "service-a",
        "service-b",
    }

    blocked = await tools.execute(
        "log_fields", {"source": "fake"}, scoped
    )
    assert not blocked.ok
    assert "不在当前服务可用范围" in blocked.content


async def test_aggregate_unsupported_source(ctx):
    class NoAgg(FakeSource):
        def capabilities(self):
            caps = super().capabilities()
            return caps.model_copy(update={"aggregate": False})

    ctx.registry.register(NoAgg(now=NOW, name="noagg"))
    tools = ToolRegistry(build_log_tools())
    result = await tools.execute(
        "log_aggregate", {"source": "noagg", "group_by": ["level"], "start": "2h"}, ctx
    )
    assert not result.ok
    assert "不支持聚合" in result.content


async def test_fields_and_sources(tools, ctx):
    fields = await tools.execute("log_fields", {"source": "fake"}, ctx)
    assert fields.ok and "service" in fields.content
    listing = await tools.execute("list_log_sources", {}, ctx)
    assert listing.ok and "fake" in listing.content


async def test_unknown_tool(tools, ctx):
    result = await tools.execute("drop_table", {}, ctx)
    assert not result.ok
    assert "未知工具" in result.content


async def test_evidence_ids_unique_per_context(tools, ctx):
    first = await tools.execute("log_search", {"start": "2h", "limit": 5}, ctx)
    second = await tools.execute("log_search", {"start": "2h", "limit": 5}, ctx)
    ids = [item.id for item in first.evidence + second.evidence]
    assert len(ids) == len(set(ids))
