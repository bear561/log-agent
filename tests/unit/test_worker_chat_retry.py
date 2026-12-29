# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_worker_chat_retry.py
@Time    : 2026-12-29
@Author  : Xiong Jie
@Desc    : 图重试语义回归测试：崩溃续跑、已完成不重跑、无检查点全新执行
"""

from __future__ import annotations

import json
import operator
from datetime import UTC, datetime, timedelta
from typing import Annotated, TypedDict

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from logagent.config import Settings
from logagent.graph import (
    BudgetState,
    GraphDeps,
    build_graph,
    resolve_graph_input,
    run_config,
)
from logagent.graph.checkpointer import build_serializer
from logagent.llm.base import LLMResponse, ToolCall, Usage
from logagent.models.log import LogEvent
from logagent.sources.fake import FakeSource
from logagent.sources.registry import SourceRegistry

NOW = datetime.now(UTC).replace(microsecond=0)


class _ScriptRouter:
    """按顺序消费脚本化响应，并记录调用档位。"""

    def __init__(self, script: list[LLMResponse]) -> None:
        self._script = list(script)
        self.calls: list[str] = []

    async def complete(
        self, tier, messages, *, tools=None, max_tokens=16000, json_mode=False
    ):
        self.calls.append(tier)
        if not self._script:
            raise AssertionError("script exhausted")
        return self._script.pop(0)

    async def aclose(self):
        return None


def _events() -> list[LogEvent]:
    return [
        LogEvent(
            id=f"e{index}",
            ts=NOW - timedelta(minutes=10 * index),
            service="payment-api",
            level="error",
            message="payment failed: timeout calling bank-gateway",
            trace_id=f"trace-{index}",
        )
        for index in range(3)
    ] + [
        LogEvent(
            id="ok1",
            ts=NOW - timedelta(minutes=5),
            service="payment-api",
            level="info",
            message="payment succeeded",
        )
    ]


def _plan() -> LLMResponse:
    return LLMResponse(
        text=json.dumps(
            {
                "objective": "排查支付超时",
                "start": (NOW - timedelta(hours=2)).isoformat(),
                "end": NOW.isoformat(),
                "services": ["payment-api"],
                "keywords": ["timeout"],
                "notes": "",
            }
        ),
        usage=Usage(tokens_in=100, tokens_out=50),
    )


def _search(level: str) -> LLMResponse:
    return LLMResponse(
        tool_calls=[
            ToolCall(
                id="c1",
                name="log_search",
                arguments={
                    "services": ["payment-api"],
                    "levels": [level],
                    "keywords": [],
                    "start": (NOW - timedelta(hours=2)).isoformat(),
                    "end": NOW.isoformat(),
                    "limit": 10,
                },
            )
        ],
        usage=Usage(tokens_in=200, tokens_out=60),
    )


def _done() -> LLMResponse:
    return LLMResponse(
        text="取证小结", usage=Usage(tokens_in=150, tokens_out=40)
    )


def _synth() -> LLMResponse:
    return LLMResponse(
        text=json.dumps(
            {
                "answer": "payment-api 调用 bank-gateway 超时 [ev-0001]。",
                "evidence_ids": ["ev-0001"],
                "confidence": "medium",
                "follow_ups": [],
                "missing_evidence": [],
            },
            ensure_ascii=False,
        ),
        usage=Usage(tokens_in=300, tokens_out=120),
    )


def _state(settings: Settings) -> dict:
    return {
        "run_id": "run-1",
        "tenant_id": "t1",
        "mode": "chat",
        "question": "payment-api 最近为什么支付超时？",
        "service": "payment-api",
        "evidence": [],
        "errors": [],
        "budget": BudgetState.from_settings(settings),
    }


def _graph(script: list[LLMResponse]):
    """构建带内存检查点的对话图，返回（图, 路由器, 配置）。"""
    settings = Settings(
        _env_file=None,
        environment="test",
        llm_api_key="k",
        llm_model="m",
        checkpointer="memory",
    )
    router = _ScriptRouter(script)
    deps = GraphDeps(
        router=router,
        sources=SourceRegistry([FakeSource(events=_events(), now=NOW)]),
        settings=settings,
        now=lambda: NOW,
    )
    graph = build_graph(deps, MemorySaver(serde=build_serializer()))
    return graph, router, settings


async def test_completed_checkpoint_is_reused_without_re_execution():
    """图已跑完但结果未落库时，重试不得重跑：复用最终状态。"""
    graph, router, settings = _graph(
        [_plan(), _search("error"), _done(), _synth()]
    )
    config = run_config("t-completed")
    first = await graph.ainvoke(_state(settings), config)
    assert len(router.calls) == 4
    assert [item.locator for item in first["evidence"]] == [
        "fake:e0",
        "fake:e1",
        "fake:e2",
    ]

    plan = await resolve_graph_input(graph, "t-completed", _state(settings))
    assert plan.graph_input is None
    assert plan.should_execute is False

    # 复用最终状态：不产生新的模型调用，证据与答案保持上一轮结果。
    snapshot = await graph.aget_state(config)
    assert len(router.calls) == 4
    assert [item.locator for item in snapshot.values["evidence"]] == [
        "fake:e0",
        "fake:e1",
        "fake:e2",
    ]
    assert snapshot.values["answer"] is not None


async def test_reinvoking_completed_thread_leaks_previous_evidence():
    """记录危险行为：已完成线程用新输入重跑会合并上一轮 pending_evidence。

    这是 resolve_graph_input 拒绝重跑已完成线程的原因；LangGraph 行为变化时需重新评估。
    """
    graph, _router, settings = _graph(
        [
            _plan(),
            _search("error"),
            _done(),
            _synth(),
            _plan(),
            _search("info"),
            _done(),
            _synth(),
        ]
    )
    config = run_config("t-leak")
    await graph.ainvoke(_state(settings), config)
    second = await graph.ainvoke(_state(settings), config)

    # 第二轮只查了 info，却带着上一轮的 3 条 error 证据。
    assert len(second["pending_evidence"]) == 4
    assert [item.locator for item in second["evidence"]] == [
        "fake:e0",
        "fake:e1",
        "fake:e2",
        "fake:ok1",
    ]


async def test_pending_checkpoint_resumes_from_checkpoint():
    """崩溃后存在待执行节点：续跑，不重跑已完成节点。"""
    calls = {"a": 0, "b": 0}

    class S(TypedDict):
        items: Annotated[list[str], operator.add]

    async def node_a(state: S):
        calls["a"] += 1
        return {"items": ["a"]}

    async def node_b(state: S):
        calls["b"] += 1
        if calls["b"] == 1:
            raise RuntimeError("worker crash")
        return {"items": ["b"]}

    builder = StateGraph(S)
    builder.add_node("a", node_a)
    builder.add_node("b", node_b)
    builder.add_edge(START, "a")
    builder.add_edge("a", "b")
    builder.add_edge("b", END)
    graph = builder.compile(checkpointer=MemorySaver())

    config = run_config("t-pending")
    with pytest.raises(RuntimeError):
        await graph.ainvoke({"items": []}, config)

    plan = await resolve_graph_input(graph, "t-pending", {"items": []})
    assert plan.graph_input is None
    assert plan.should_execute is True

    result = await graph.ainvoke(plan.graph_input, config)
    assert calls == {"a": 1, "b": 2}
    assert result["items"] == ["a", "b"]


async def test_missing_checkpoint_starts_fresh():
    """无检查点：使用传入状态全新执行。"""
    graph, _router, settings = _graph([])
    state = _state(settings)

    plan = await resolve_graph_input(graph, "t-fresh", state)
    assert plan.graph_input is state
    assert plan.should_execute is True
