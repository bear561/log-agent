# -*- coding: utf-8 -*-
"""
@File    : tests/graph/test_p7c_collab_graph.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : P7c 多 Agent 协作测试：按需重调度、共享上下文与重复工具调用去重
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

from langgraph.checkpoint.memory import MemorySaver

from logagent.config import Settings
from logagent.graph import (
    BudgetState,
    GraphDeps,
    build_graph,
    final_state,
    iter_run_events,
    run_config,
)
from logagent.graph.build import select_analysts_for_retry
from logagent.graph.nodes.analyst import run_react_analyst
from logagent.graph.nodes.code_analyst import make_code_analyst_node
from logagent.knowledge.services import KnowledgeServices
from logagent.llm.base import LLMResponse, ToolCall, Usage
from logagent.models.incident import (
    AlertPayload,
    Evidence,
    EvidenceKind,
    IncidentReport,
)
from logagent.models.log import LogEvent
from logagent.repos.services import CodeServices
from logagent.sources.fake import FakeSource
from logagent.sources.registry import SourceRegistry
from logagent.storage.models import Service
from logagent.tools.base import Tool, ToolContext, ToolRegistry, ToolResult

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

_PROMPT_NODES = [
    ("规划器", "plan"),
    ("日志取证分析员", "log_analyst"),
    ("代码取证分析员", "code_analyst"),
    ("知识取证分析员", "knowledge_analyst"),
    ("根因假设审查员", "critic"),
    ("根因分析员", "hypotheses"),
]


class RoutingRouter:
    def __init__(self, queues: dict[str, list]) -> None:
        self.queues = {key: list(value) for key, value in queues.items()}
        self.calls: list[dict] = []

    @staticmethod
    def _classify(system: str) -> str:
        for needle, node in _PROMPT_NODES:
            if needle in system:
                return node
        raise AssertionError(f"unknown prompt: {system[:60]}")

    async def complete(
        self,
        tier,
        messages,
        *,
        tools=None,
        max_tokens=16000,
        json_mode=False,
    ):
        del tier, tools, max_tokens, json_mode
        node = self._classify(messages[0].content)
        self.calls.append(
            {
                "node": node,
                "messages": list(messages),
                "user": messages[-1].content,
            }
        )
        queue = self.queues.get(node)
        if not queue:
            raise AssertionError(f"script exhausted for {node}")
        item = queue.pop(0)
        if callable(item):
            return item(messages)
        return item

    def model_for(self, tier: str) -> str:
        del tier
        return "fake-strong"

    async def aclose(self) -> None:
        return None


class DummyRouter:
    def model_for(self, tier: str) -> str:
        del tier
        return "fake"

    async def aclose(self) -> None:
        return None


def _settings(tmp_path, **over) -> Settings:
    base = {
        "environment": "test",
        "llm_api_key": "k",
        "llm_model": "m",
        "checkpointer": "memory",
        "human_review_severity": "never",
        "critic_max_rounds": 1,
        "embedding_provider": "hash",
        "embedding_dimensions": 16,
        "runbook_dir": str(tmp_path / "runbooks"),
        "knowledge_top_k": 5,
    }
    base.update(over)
    return Settings(_env_file=None, **base)


def _alert_state(settings: Settings) -> dict:
    alert = AlertPayload(
        source="eval",
        name="HighTimeout",
        severity="warning",
        service="payment-api",
        labels={"service": "payment-api"},
        annotations={"summary": "bank gateway timeout"},
        starts_at=NOW - timedelta(minutes=30),
    )
    budget = BudgetState.from_settings(settings)
    budget.started_at = NOW
    return {
        "run_id": "run-p7c",
        "tenant_id": "t1",
        "mode": "alert",
        "incident_id": "inc-p7c",
        "question": "HighTimeout payment-api",
        "service": "payment-api",
        "since": (NOW - timedelta(hours=2)).isoformat(),
        "until": NOW.isoformat(),
        "alert": alert,
        "plan": None,
        "pending_evidence": [],
        "evidence": [],
        "draft": None,
        "critiques": [],
        "verification_rounds": 0,
        "verification_hints": [],
        "needs_more_evidence": False,
        "review": None,
        "answer": None,
        "report": None,
        "budget": budget,
        "errors": [],
    }


def _plan_response() -> LLMResponse:
    return LLMResponse(
        text=json.dumps(
            {
                "objective": "排查 payment-api 超时",
                "start": (NOW - timedelta(hours=2)).isoformat(),
                "end": NOW.isoformat(),
                "services": ["payment-api"],
                "keywords": ["timeout", "bank"],
                "notes": "",
            }
        ),
        usage=Usage(tokens_in=20, tokens_out=10),
    )


def _text(text: str) -> LLMResponse:
    return LLMResponse(text=text, usage=Usage(tokens_in=10, tokens_out=5))


def _log_tool_call() -> LLMResponse:
    return LLMResponse(
        tool_calls=[
            ToolCall(
                id="log-1",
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
        usage=Usage(tokens_in=20, tokens_out=10),
    )


def _runbook_tool_call() -> LLMResponse:
    return LLMResponse(
        tool_calls=[
            ToolCall(
                id="k-1",
                name="runbook_search",
                arguments={
                    "query": "bank gateway timeout",
                    "service": "payment-api",
                    "limit": 3,
                },
            )
        ],
        usage=Usage(tokens_in=10, tokens_out=5),
    )


def _hypotheses_response(messages) -> LLMResponse:
    user = messages[-1].content
    pairs = re.findall(r"\[(ev-\d+)\] kind=(\w+)", user)
    cited = [evidence_id for evidence_id, _kind in pairs][:2]
    hypotheses = []
    if cited:
        refs = " ".join(f"[{item}]" for item in cited)
        hypotheses.append(
            {
                "id": "h1",
                "title": "bank gateway 超时",
                "mechanism": f"日志与 runbook 指向超时 {refs}",
                "category": "unknown",
                "evidence_ids": cited,
                "confidence": "medium",
                "verification": [],
            }
        )
    payload = {
        "summary": "综合证据形成假设" if hypotheses else "证据不足",
        "hypotheses": hypotheses,
        "impact": "",
        "suggested_actions": ["检查 bank gateway"],
        "confidence": "medium" if hypotheses else "low",
        "missing_evidence": [],
    }
    return LLMResponse(
        text=json.dumps(payload, ensure_ascii=False),
        usage=Usage(tokens_in=20, tokens_out=10),
    )


def _critic_response(needs_more: bool, focus: list[str] | None = None):
    def build(messages) -> LLMResponse:
        user = messages[-1].content
        marker = "待审查假设:\n"
        hypotheses = (
            json.loads(user.split(marker, 1)[1]) if marker in user else []
        )
        critiques = [
            {
                "hypothesis_id": item["id"],
                "verdict": "supported",
                "issues": [],
                "needs_more_evidence": needs_more,
                "suggested_query": "补充 runbook" if needs_more else None,
            }
            for item in hypotheses
        ]
        return LLMResponse(
            text=json.dumps(
                {
                    "critiques": critiques,
                    "needs_more_evidence": needs_more,
                    "focus": list(focus or []),
                },
                ensure_ascii=False,
            ),
            usage=Usage(tokens_in=10, tokens_out=5),
        )

    return build


def _events() -> list[LogEvent]:
    return [
        LogEvent(
            id="e1",
            ts=NOW - timedelta(minutes=5),
            service="payment-api",
            level="error",
            message="payment failed: timeout calling bank-gateway",
            trace_id="trace-1",
        )
    ]


def _write_runbook(tmp_path) -> None:
    directory = tmp_path / "runbooks" / "t1"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "payment.md").write_text(
        "# Payment Runbook\n\n## Timeout\n"
        "bank gateway timeout: retry and open circuit breaker.\n",
        encoding="utf-8",
    )


def test_select_analysts_uses_gaps_hints_and_configuration():
    settings = Settings(_env_file=None, environment="test")
    base_state: dict = {
        "evidence": [],
        "verification_hints": [],
    }
    deps_no_code = GraphDeps(
        router=DummyRouter(),  # type: ignore[arg-type]
        sources=SourceRegistry(),
        settings=settings,
    )
    # 无代码/知识配置：只有日志分析员可用
    assert select_analysts_for_retry(
        base_state, deps_no_code  # type: ignore[arg-type]
    ) == ["log_analyst"]

    deps_code = GraphDeps(
        router=DummyRouter(),  # type: ignore[arg-type]
        sources=SourceRegistry(),
        settings=settings,
        code=object(),  # type: ignore[arg-type]
    )
    log_evidence = Evidence(
        id="ev-0001",
        kind=EvidenceKind.LOG,
        source="fake",
        locator="fake:e1",
        excerpt="timeout",
    )
    code_evidence = Evidence(
        id="ev-0002",
        kind=EvidenceKind.CODE,
        source="repo",
        locator="repo@abc:src/pay.py:1",
        excerpt="raise",
    )
    state_with_log: dict = {
        "evidence": [log_evidence],
        "verification_hints": [],
    }
    # 日志证据已有且无提示：只补缺失的代码证据
    assert select_analysts_for_retry(
        state_with_log, deps_code  # type: ignore[arg-type]
    ) == ["code_analyst"]

    state_all: dict = {
        "evidence": [log_evidence, code_evidence],
        "verification_hints": ["检查堆栈 stacktrace"],
    }
    assert select_analysts_for_retry(
        state_all, deps_code  # type: ignore[arg-type]
    ) == ["code_analyst"]

    # 提示没有命中任何领域且证据齐全时回退到全部可用分析员
    state_no_match: dict = {
        "evidence": [log_evidence, code_evidence],
        "verification_hints": ["请进一步确认"],
    }
    assert select_analysts_for_retry(
        state_no_match, deps_code  # type: ignore[arg-type]
    ) == ["log_analyst", "code_analyst"]


async def test_critic_retry_dispatches_only_relevant_analyst(
    tmp_path, session_scope_factory
):
    _write_runbook(tmp_path)
    settings = _settings(tmp_path)
    knowledge = KnowledgeServices(
        settings=settings, session_scope=session_scope_factory
    )
    router = RoutingRouter(
        {
            "plan": [_plan_response()],
            "log_analyst": [_log_tool_call(), _text("日志取证完成")],
            "knowledge_analyst": [
                _runbook_tool_call(),
                _text("首轮知识取证完成"),
                _text("补充知识取证完成"),
            ],
            "hypotheses": [_hypotheses_response, _hypotheses_response],
            "critic": [
                _critic_response(True, ["请补充 runbook 处置"]),
                _critic_response(False),
            ],
        }
    )
    deps = GraphDeps(
        router=router,  # type: ignore[arg-type]
        sources=SourceRegistry([FakeSource(events=_events(), now=NOW)]),
        settings=settings,
        now=lambda: NOW,
        code=None,
        knowledge=knowledge,
    )
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(
        _alert_state(settings), run_config("p7c:retry")
    )
    nodes = [call["node"] for call in router.calls]
    assert nodes.count("plan") == 1
    # 每个分析员的一次运行包含工具调用与收尾两次 LLM 调用：
    # log_analyst 首轮 2 次后不再重跑；knowledge_analyst 首轮 2 次 + 补充 1 次
    assert nodes.count("log_analyst") == 2
    assert nodes.count("knowledge_analyst") == 3
    assert nodes.count("hypotheses") == 2
    assert nodes.count("critic") == 2

    knowledge_calls = [
        call for call in router.calls if call["node"] == "knowledge_analyst"
    ]
    retry_user = knowledge_calls[-1]["user"]
    retry_context = json.loads(retry_user)
    assert "请补充 runbook 处置" in retry_context["verification_hints"]
    assert retry_context["existing_evidence"]
    assert retry_context["previous_hypotheses"]
    assert any(
        item["kind"] == "knowledge"
        for item in retry_context["existing_evidence"]
    )

    first_log_context = json.loads(
        next(
            call["user"]
            for call in router.calls
            if call["node"] == "log_analyst"
        )
    )
    assert "existing_evidence" in first_log_context
    assert first_log_context["existing_evidence"] == []

    report = result["report"]
    assert isinstance(report, IncidentReport)
    assert report.dangling_evidence_ids() == []
    assert any(item.kind.value == "knowledge" for item in report.evidence)


async def test_duplicate_tool_call_reused_without_extra_budget(tmp_path):
    settings = _settings(tmp_path)
    duplicate_calls = LLMResponse(
        tool_calls=[
            ToolCall(
                id="log-1",
                name="log_search",
                arguments={
                    "services": ["payment-api"],
                    "levels": ["error"],
                    "keywords": ["timeout"],
                    "start": (NOW - timedelta(hours=2)).isoformat(),
                    "end": NOW.isoformat(),
                    "limit": 10,
                },
            ),
            ToolCall(
                id="log-2",
                name="log_search",
                arguments={
                    "limit": 10,
                    "end": NOW.isoformat(),
                    "start": (NOW - timedelta(hours=2)).isoformat(),
                    "keywords": ["timeout"],
                    "levels": ["error"],
                    "services": ["payment-api"],
                },
            ),
        ],
        usage=Usage(tokens_in=20, tokens_out=10),
    )
    router = RoutingRouter(
        {
            "plan": [_plan_response()],
            "log_analyst": [duplicate_calls, _text("日志取证完成")],
            "hypotheses": [
                LLMResponse(
                    text=json.dumps(
                        {
                            "summary": "s",
                            "hypotheses": [],
                            "confidence": "low",
                        }
                    ),
                    usage=Usage(tokens_in=10, tokens_out=5),
                )
            ],
            "critic": [
                LLMResponse(
                    text=json.dumps(
                        {"critiques": [], "needs_more_evidence": False}
                    ),
                    usage=Usage(tokens_in=10, tokens_out=5),
                )
            ],
        }
    )
    deps = GraphDeps(
        router=router,  # type: ignore[arg-type]
        sources=SourceRegistry([FakeSource(events=_events(), now=NOW)]),
        settings=settings,
        now=lambda: NOW,
        code=None,
        knowledge=None,
    )
    graph = build_graph(deps, MemorySaver())
    events: list[dict] = []
    async for event in iter_run_events(
        graph, _alert_state(settings), "p7c:dedupe"
    ):
        events.append(event)
    snapshot = await final_state(graph, "p7c:dedupe")
    values = snapshot.values
    budget = values["budget"]
    assert budget.tool_calls_used == 1
    cached_events = [
        event
        for event in events
        if event.get("type") == "tool_result"
        and event.get("cached") is True
    ]
    assert len(cached_events) == 1
    assert cached_events[0]["tool"] == "log_search"
    tool_calls = [
        event for event in events if event.get("type") == "tool_call"
    ]
    assert len(tool_calls) == 2
    report = values["report"]
    assert isinstance(report, IncidentReport)
    assert report.evidence


async def test_code_analyst_stops_after_fatal_config_degradation(tmp_path):
    settings = _settings(tmp_path)
    calls = 0

    async def degraded_code(args, ctx):
        nonlocal calls
        calls += 1
        return ToolResult(
            ok=True,
            degraded=True,
            reason="no_catalog_deploys",
            content="未找到服务目录部署记录",
        )

    tools = ToolRegistry(
        [
            Tool(
                name="code_search",
                description="degraded code search",
                handler=degraded_code,
            )
        ]
    )
    router = RoutingRouter(
        {
            "code_analyst": [
                LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="c1",
                            name="code_search",
                            arguments={"query": "payment timeout"},
                        )
                    ],
                    usage=Usage(tokens_in=10, tokens_out=5),
                ),
                _text("不应该被消费"),
            ]
        }
    )
    deps = GraphDeps(
        router=router,  # type: ignore[arg-type]
        sources=SourceRegistry(),
        settings=settings,
        now=lambda: NOW,
    )
    state = _alert_state(settings)
    result = await run_react_analyst(
        deps=deps,
        state=state,  # type: ignore[arg-type]
        node_name="code_analyst",
        prompt_name="code_analyst",
        tools=tools,
        ctx=ToolContext(
            tenant_id="t1",
            registry=SourceRegistry(),
            settings=settings,
            now=lambda: NOW,
        ),
        start_detail="",
        context={},
    )
    assert calls == 1
    assert len(router.calls) == 1
    assert state["budget"].tool_calls_used == 1
    assert result["pending_evidence"] == []
    assert "code_degraded" in state["budget"].degraded_flags


async def test_knowledge_analyst_stops_after_two_empty_searches(tmp_path):
    settings = _settings(tmp_path)
    searches: list[str] = []

    async def empty_search(args, ctx):
        del args, ctx
        searches.append("search")
        return ToolResult(ok=True, content="未找到匹配 runbook。", evidence=[])

    tools = ToolRegistry(
        [
            Tool(
                name="runbook_search",
                description="empty runbook search",
                handler=empty_search,
                args_model=None,
            )
        ]
    )
    router = RoutingRouter(
        {
            "knowledge_analyst": [
                LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="k1",
                            name="runbook_search",
                            arguments={"query": "first query"},
                        )
                    ],
                    usage=Usage(tokens_in=10, tokens_out=5),
                ),
                LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="k2",
                            name="runbook_search",
                            arguments={"query": "second query"},
                        )
                    ],
                    usage=Usage(tokens_in=10, tokens_out=5),
                ),
                _text("不应该被消费"),
            ]
        }
    )
    deps = GraphDeps(
        router=router,  # type: ignore[arg-type]
        sources=SourceRegistry(),
        settings=settings,
        now=lambda: NOW,
    )
    state = _alert_state(settings)
    result = await run_react_analyst(
        deps=deps,
        state=state,  # type: ignore[arg-type]
        node_name="knowledge_analyst",
        prompt_name="knowledge_analyst",
        tools=tools,
        ctx=ToolContext(
            tenant_id="t1",
            registry=SourceRegistry(),
            settings=settings,
            now=lambda: NOW,
        ),
        start_detail="",
        context={},
    )
    assert len(searches) == 2
    assert len(router.calls) == 2
    assert state["budget"].tool_calls_used == 2
    assert result["pending_evidence"] == []


async def test_code_analyst_skips_service_without_repo_or_deploy_mapping(
    tmp_path, session_factory, session_scope_factory
):
    with session_factory() as session:
        session.add(
            Service(
                tenant_id="t1",
                name="payment-api",
                is_active=True,
                entry={
                    "service": "payment-api",
                    "repos": [],
                    "deploys": {},
                },
            )
        )
        session.commit()
    settings = _settings(tmp_path)
    code = CodeServices(
        settings=settings,
        session_scope=session_scope_factory,
        enqueue_index=lambda *args: None,  # type: ignore[arg-type]
    )
    deps = GraphDeps(
        router=DummyRouter(),  # type: ignore[arg-type]
        sources=SourceRegistry(),
        settings=settings,
        now=lambda: NOW,
        code=code,
    )
    state = _alert_state(settings)
    node = make_code_analyst_node(deps)
    result = await node(state)  # type: ignore[arg-type]
    assert result == {"pending_evidence": [], "errors": []}
    assert state["budget"].tool_calls_used == 0
