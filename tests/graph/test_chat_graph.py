# -*- coding: utf-8 -*-
"""
@File    : tests/graph/test_chat_graph.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 图端到端测试：使用脚本化假 router，不调用真实 LLM
"""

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
    iter_run_events,
    run_config,
)
from logagent.llm.base import LLMError, LLMResponse, ToolCall, Usage
from logagent.models.agent import ChatAnswer, InvestigationPlan
from logagent.models.log import LogEvent
from logagent.sources.fake import FakeSource
from logagent.sources.registry import SourceRegistry

NOW = datetime.now(UTC).replace(microsecond=0)


class FakeRouter:
    """按调用顺序消费脚本化响应，并记录每次调用。"""

    def __init__(self, script: list) -> None:
        self._script = list(script)
        self.calls: list[dict] = []

    async def complete(self, tier, messages, *, tools=None, max_tokens=16000, json_mode=False):
        self.calls.append(
            {"tier": tier, "messages": list(messages), "tools": tools, "json_mode": json_mode}
        )
        if not self._script:
            raise AssertionError("FakeRouter script exhausted")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def aclose(self):
        return None


def _events() -> list[LogEvent]:
    return [
        LogEvent(
            id=f"e{i}",
            ts=NOW - timedelta(minutes=10 * i),
            service="payment-api",
            level="error",
            message="payment failed: timeout calling bank-gateway",
            trace_id=f"trace-{i}",
        )
        for i in range(3)
    ] + [
        LogEvent(
            id="ok1",
            ts=NOW - timedelta(minutes=5),
            service="payment-api",
            level="info",
            message="payment succeeded",
        )
    ]


def _settings(**kwargs) -> Settings:
    base = {
        "environment": "test",
        "llm_api_key": "k",
        "llm_model": "m",
        "checkpointer": "memory",
    }
    base.update(kwargs)
    return Settings(_env_file=None, **base)


def _deps(script: list, **settings_kwargs) -> tuple[GraphDeps, FakeRouter]:
    settings = _settings(**settings_kwargs)
    router = FakeRouter(script)
    registry = SourceRegistry([FakeSource(events=_events(), now=NOW)])
    return GraphDeps(router=router, sources=registry, settings=settings, now=lambda: NOW), router


def _plan_response() -> LLMResponse:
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


def _tool_response(call_id: str = "c1") -> LLMResponse:
    return LLMResponse(
        tool_calls=[
            ToolCall(
                id=call_id,
                name="log_search",
                arguments={
                    "services": ["payment-api"],
                    "levels": ["error"],
                    "keywords": ["timeout"],
                    "start": (NOW - timedelta(hours=2)).isoformat(),
                    "end": NOW.isoformat(),
                    "limit": 10,
                },
            )
        ],
        usage=Usage(tokens_in=200, tokens_out=60),
    )


def _done_response() -> LLMResponse:
    return LLMResponse(
        text="取证小结：发现 3 条超时错误 [ev-0001]", usage=Usage(tokens_in=150, tokens_out=40)
    )


def _synth_response(evidence_ids: list[str]) -> LLMResponse:
    return LLMResponse(
        text=json.dumps(
            {
                "answer": "payment-api 调用 bank-gateway 超时 [ev-0001]。",
                "evidence_ids": evidence_ids,
                "confidence": "medium",
                "follow_ups": ["检查 bank-gateway 健康度"],
                "missing_evidence": ["code", "change"],
            },
            ensure_ascii=False,
        ),
        usage=Usage(tokens_in=300, tokens_out=120),
    )


def _input(settings: Settings) -> dict:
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


async def test_chat_end_to_end():
    deps, router = _deps(
        [_plan_response(), _tool_response(), _done_response(), _synth_response(["ev-0001"])]
    )
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(_input(deps.settings), run_config("t-e2e"))

    answer = result["answer"]
    assert answer is not None
    assert answer.evidence_ids == ["ev-0001"]
    known = {item.id for item in result["evidence"]}
    assert set(answer.evidence_ids) <= known
    assert len(result["evidence"]) == 3
    assert answer.confidence.value == "medium"
    assert not result["budget"].degraded_flags
    assert [call["tier"] for call in router.calls] == ["cheap", "strong", "strong", "strong"]
    # 分析节点看到了工具定义，综合节点没有
    assert router.calls[1]["tools"]
    assert router.calls[3]["tools"] is None


async def test_budget_exhaustion_skips_synthesis():
    deps, router = _deps(
        [_plan_response(), _tool_response()], agent_max_tool_calls=1
    )
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(_input(deps.settings), run_config("t-budget"))

    assert len(router.calls) == 2  # 规划 + 一轮分析，未进入综合
    flags = result["budget"].degraded_flags
    assert "tool_call_budget" in flags
    assert "report_degraded" in flags
    assert result["answer"] is not None
    assert result["answer"].confidence.value == "low"
    assert result["evidence"]  # 部分证据仍会输出


async def test_dangling_citation_retried_then_fixed():
    deps, _ = _deps(
        [
            _plan_response(),
            _tool_response(),
            _done_response(),
            _synth_response(["ev-9999"]),
            _synth_response(["ev-0001"]),
        ]
    )
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(_input(deps.settings), run_config("t-cite"))
    answer = result["answer"]
    assert answer.evidence_ids == ["ev-0001"]
    assert "citation_degraded" not in result["budget"].degraded_flags


async def test_dangling_citation_stripped_after_two_failures():
    deps, _ = _deps(
        [
            _plan_response(),
            _tool_response(),
            _done_response(),
            _synth_response(["ev-9999"]),
            _synth_response(["ev-9999", "ev-0001"]),
        ]
    )
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(_input(deps.settings), run_config("t-cite2"))
    answer = result["answer"]
    assert answer.evidence_ids == ["ev-0001"]
    assert answer.confidence.value == "low"
    assert "citation_degraded" in result["budget"].degraded_flags


async def test_llm_unavailable_produces_degraded_report():
    deps, _ = _deps([LLMError("model down")] * 4)
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(_input(deps.settings), run_config("t-down"))
    flags = result["budget"].degraded_flags
    assert "llm_unavailable" in flags
    assert "report_degraded" in flags
    answer = result["answer"]
    assert answer is not None
    assert answer.confidence.value == "low"
    assert result["errors"]


async def test_plan_window_clamped():
    bad_plan = LLMResponse(
        text=json.dumps(
            {
                "objective": "x",
                "start": (NOW - timedelta(days=30)).isoformat(),
                "end": (NOW + timedelta(days=1)).isoformat(),
                "services": [],
                "keywords": [],
            }
        )
    )
    deps, _ = _deps([bad_plan, _tool_response(), _done_response(), _synth_response(["ev-0001"])])
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(_input(deps.settings), run_config("t-clamp"))
    plan = result["plan"]
    assert plan.end <= NOW
    assert plan.end - plan.start <= timedelta(hours=deps.settings.max_query_hours)


async def test_stream_events_visible():
    deps, _ = _deps(
        [_plan_response(), _tool_response(), _done_response(), _synth_response(["ev-0001"])]
    )
    graph = build_graph(deps, MemorySaver())
    events = [
        event
        async for event in iter_run_events(graph, _input(deps.settings), "t-stream")
    ]
    types = {event["type"] for event in events}
    assert {"progress", "plan", "tool_call", "tool_result", "answer", "node_finished"} <= types
    answer_events = [event for event in events if event["type"] == "answer"]
    assert answer_events[0]["answer"]["evidence_ids"] == ["ev-0001"]


async def test_checkpoint_resume_skips_completed_nodes():
    """Worker 崩溃恢复机制：同一 thread_id 继续执行，不重跑已完成节点。"""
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

    config = run_config("t-recover")
    with pytest.raises(RuntimeError):
        await graph.ainvoke({"items": []}, config)
    # 用 None 输入恢复：待执行节点从检查点继续。
    result = await graph.ainvoke(None, config)
    assert calls["a"] == 1  # 已完成的节点不会重复执行
    assert calls["b"] == 2
    assert result["items"] == ["a", "b"]


def test_checkpoint_serializer_roundtrips_domain_types():
    """注册的 msgpack 白名单必须还原为 Pydantic 类型，而不是普通 dict。

    直接测试序列化器（无需 Docker），防止未来 LangGraph 默认启用严格 msgpack 后破坏崩溃恢复。
    """
    from logagent.graph.checkpointer import build_serializer
    from logagent.models.incident import Confidence, Evidence, EvidenceKind

    serde = build_serializer()
    payload = {
        "answer": ChatAnswer(
            answer="超时 [ev-0001]", evidence_ids=["ev-0001"], confidence=Confidence.MEDIUM
        ),
        "plan": InvestigationPlan(
            objective="x", start=NOW - timedelta(hours=1), end=NOW, services=["payment-api"]
        ),
        "budget": BudgetState(max_tokens=100, tokens_in=10, tokens_out=5),
        "evidence": [
            Evidence(
                id="ev-0001",
                kind=EvidenceKind.LOG,
                source="fake",
                locator="fake:e0",
                excerpt="timeout",
            )
        ],
    }
    restored = serde.loads_typed(serde.dumps_typed(payload))
    assert isinstance(restored["answer"], ChatAnswer)
    assert isinstance(restored["plan"], InvestigationPlan)
    assert isinstance(restored["budget"], BudgetState)
    assert isinstance(restored["evidence"][0], Evidence)
    assert restored["answer"].confidence is Confidence.MEDIUM
    assert restored["evidence"][0].kind is EvidenceKind.LOG
    assert restored["budget"].tokens_used == 15
