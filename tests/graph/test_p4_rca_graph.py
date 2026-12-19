# -*- coding: utf-8 -*-
"""
@File    : tests/graph/test_p4_rca_graph.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P4 代码感知 RCA 图测试：并行取证、证据合并、假设/Critic、人工中断与报告封顶
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from logagent.config import Settings
from logagent.graph import (
    BudgetState,
    GraphDeps,
    build_graph,
    final_state,
    iter_run_events,
    run_config,
)
from logagent.graph.budget import BudgetState as GraphBudget
from logagent.graph.nodes.finalize import build_incident_report
from logagent.graph.nodes.hypotheses import (
    ground_draft,
    make_generate_hypotheses_node,
)
from logagent.graph.nodes.merge import merge_evidence_items
from logagent.graph.nodes.verify import (
    apply_critiques,
    make_verify_hypotheses_node,
)
from logagent.llm.base import LLMError, LLMResponse, ToolCall, Usage
from logagent.models.agent import ReportDraft
from logagent.models.incident import (
    AlertPayload,
    Confidence,
    Critique,
    CritiqueVerdict,
    Evidence,
    EvidenceKind,
    Hypothesis,
    IncidentReport,
)
from logagent.repos.services import CodeServices
from logagent.sources.fake import FakeSource
from logagent.sources.registry import SourceRegistry
from logagent.storage.models import (
    CodeChunk,
    CodeSymbol,
    Repo,
    RepoCommit,
    Service,
)

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
PROD = "a" * 40

_PROMPT_NODES = [
    ("规划器", "plan"),
    ("日志取证分析员", "log_analyst"),
    ("代码取证分析员", "code_analyst"),
    ("结论综合器", "synthesize"),
    ("根因假设审查员", "critic"),
    ("根因分析员", "hypotheses"),
]


class RoutingRouter:
    """按 system 提示词分类分派脚本化响应；并行分支互不干扰。"""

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
        node = self._classify(messages[0].content)
        self.calls.append(
            {
                "node": node,
                "tier": tier,
                "tools": [tool.name for tool in tools] if tools else None,
                "messages": list(messages),
                "json_mode": json_mode,
            }
        )
        queue = self.queues.get(node)
        if not queue:
            raise AssertionError(f"script exhausted for {node}")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(messages)
        return item

    def model_for(self, tier: str) -> str:
        return "fake-strong" if tier == "strong" else "fake-cheap"

    async def aclose(self) -> None:
        return None


def _settings(**over) -> Settings:
    base = {
        "environment": "test",
        "llm_api_key": "k",
        "llm_model": "m",
        "checkpointer": "memory",
        "human_review_severity": "never",
    }
    base.update(over)
    return Settings(_env_file=None, **base)


def _events() -> list:
    from logagent.models.log import LogEvent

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
    ]


def _seed_code(session_factory) -> None:
    with session_factory() as session:
        repo = Repo(
            tenant_id="t1",
            name="acme/payment-api",
            provider="generic",
            url="https://git.example/pay.git",
        )
        session.add(repo)
        session.flush()
        session.add(
            RepoCommit(
                tenant_id="t1",
                repo_id=repo.id,
                commit=PROD,
                status="ready",
                indexed_at=NOW,
            )
        )
        session.add(
            Service(
                tenant_id="t1",
                name="payment-api",
                is_active=True,
                entry={
                    "service": "payment-api",
                    "log_sources": [],
                    "owners": ["@payment-team"],
                    "repos": [
                        {
                            "provider": "generic",
                            "project": "acme/payment-api",
                            "path_prefix": "",
                            "language": "python",
                        }
                    ],
                    "deploys": {"prod": {"commit": PROD[:8], "by": "ci"}},
                },
            )
        )
        session.add(
            CodeSymbol(
                tenant_id="t1",
                repo_id=repo.id,
                commit=PROD,
                path="src/pay.py",
                symbol="src.pay.charge",
                kind="function",
                language="python",
                start_line=1,
                end_line=4,
                signature="def charge():",
            )
        )
        session.add(
            CodeChunk(
                tenant_id="t1",
                repo_id=repo.id,
                commit=PROD,
                path="src/pay.py",
                symbol="src.pay.charge",
                language="python",
                start_line=1,
                end_line=4,
                chunk_kind="symbol",
                content=(
                    "def charge():\n"
                    "    raise TimeoutError('bank gateway timeout')\n"
                ),
            )
        )
        session.commit()


def _plan_response() -> LLMResponse:
    return LLMResponse(
        text=json.dumps(
            {
                "objective": "排查 payment-api 超时",
                "start": (NOW - timedelta(hours=2)).isoformat(),
                "end": NOW.isoformat(),
                "services": ["payment-api"],
                "keywords": ["timeout", "charge"],
                "notes": "",
            }
        ),
        usage=Usage(tokens_in=50, tokens_out=20),
    )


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
        usage=Usage(tokens_in=60, tokens_out=30),
    )


def _code_tool_call() -> LLMResponse:
    return LLMResponse(
        tool_calls=[
            ToolCall(
                id="code-1",
                name="resolve_stacktrace",
                arguments={
                    "stacktrace": (
                        "Traceback (most recent call last):\n"
                        '  File "src/pay.py", line 2, in charge\n'
                        "TimeoutError: bank gateway timeout\n"
                    ),
                    "service": "payment-api",
                },
            )
        ],
        usage=Usage(tokens_in=70, tokens_out=35),
    )


def _text(text: str) -> LLMResponse:
    return LLMResponse(text=text, usage=Usage(tokens_in=40, tokens_out=20))


def _evidence_by_kind(messages) -> dict[str, list[str]]:
    user = messages[-1].content
    pairs = re.findall(r"\[(ev-\d+)\] kind=(\w+)", user)
    grouped: dict[str, list[str]] = {}
    for evidence_id, kind in pairs:
        grouped.setdefault(kind, []).append(evidence_id)
    return grouped


def _hypotheses_response(messages) -> LLMResponse:
    grouped = _evidence_by_kind(messages)
    log_ids = grouped.get("log", [])
    code_ids = grouped.get("code", [])
    cited = [*log_ids[:1], *code_ids[:1]] or log_ids[:1] + code_ids[:1]
    return LLMResponse(
        text=json.dumps(
            {
                "summary": "bank gateway 调用超时导致支付失败",
                "hypotheses": [
                    {
                        "id": "h1",
                        "title": "charge 调用 bank gateway 超时",
                        "mechanism": (
                            f"日志出现 timeout，代码 charge 抛出 TimeoutError "
                            f"（{[*log_ids[:1], *code_ids[:1]]}）"
                        ),
                        "category": "code_defect",
                        "evidence_ids": cited,
                        "confidence": "high",
                        "verification": ["检查 bank-gateway 超时配置"],
                    }
                ],
                "impact": "payment-api 支付请求失败",
                "suggested_actions": ["检查 bank-gateway 健康度"],
                "confidence": "high",
                "missing_evidence": [],
            },
            ensure_ascii=False,
        ),
        usage=Usage(tokens_in=100, tokens_out=80),
    )


def _critic_response(needs_more: bool = False, focus=None):
    def build(messages) -> LLMResponse:
        marker = "待审查假设:\n"
        user = messages[-1].content
        raw = user.split(marker, 1)[1]
        hypotheses = json.loads(raw)
        critiques = [
            {
                "hypothesis_id": item["id"],
                "verdict": "supported",
                "issues": [],
                "needs_more_evidence": needs_more,
                "suggested_query": "bank timeout" if needs_more else None,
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
            usage=Usage(tokens_in=80, tokens_out=40),
        )

    return build


def _alert_state(settings: Settings, severity: str = "warning") -> dict:
    alert = AlertPayload(
        source="alertmanager",
        name="HighErrorRate",
        severity=severity,
        service="payment-api",
        labels={"service": "payment-api"},
        annotations={"summary": "payment timeout"},
        starts_at=NOW - timedelta(minutes=30),
    )
    budget = BudgetState.from_settings(settings)
    budget.started_at = NOW
    return {
        "run_id": "run-alert",
        "tenant_id": "t1",
        "mode": "alert",
        "incident_id": "inc-1",
        "question": "HighErrorRate payment-api",
        "service": "payment-api",
        "since": None,
        "until": None,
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


def _deps(
    router,
    settings: Settings,
    *,
    code=None,
) -> GraphDeps:
    return GraphDeps(
        router=router,
        sources=SourceRegistry([FakeSource(events=_events(), now=NOW)]),
        settings=settings,
        now=lambda: NOW,
        code=code,
    )


async def test_alert_rca_end_to_end_with_parallel_log_and_code(
    session_factory, session_scope_factory
):
    _seed_code(session_factory)
    settings = _settings()
    router = RoutingRouter(
        {
            "plan": [_plan_response()],
            "log_analyst": [_log_tool_call(), _text("日志取证完成 [ev-0001]")],
            "code_analyst": [_code_tool_call(), _text("代码取证完成 [code-0001]")],
            "hypotheses": [_hypotheses_response],
            "critic": [_critic_response()],
        }
    )
    code = CodeServices(settings=settings, session_scope=session_scope_factory)
    deps = _deps(router, settings, code=code)
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(
        _alert_state(settings), run_config("incident:inc-1")
    )

    report = result["report"]
    assert isinstance(report, IncidentReport)
    assert report.confidence is Confidence.HIGH
    assert report.needs_human is False
    assert report.prompt_version == "v20261219"
    assert report.model == "fake-strong"
    assert report.dangling_evidence_ids() == []
    kinds = {item.kind for item in report.evidence}
    assert {EvidenceKind.LOG, EvidenceKind.CODE} <= kinds
    code_evidence = next(
        item for item in report.evidence if item.kind is EvidenceKind.CODE
    )
    assert code_evidence.locator == (
        f"acme/payment-api@{PROD}:src/pay.py:2"
    )
    assert [item.id for item in report.evidence] == [
        f"ev-{index:04d}"
        for index in range(1, len(report.evidence) + 1)
    ]
    assert report.hypotheses and report.hypotheses[0].evidence_ids
    known_ids = {item.id for item in report.evidence}
    assert set(report.hypotheses[0].evidence_ids) <= known_ids
    assert report.hypotheses[0].confidence is Confidence.HIGH

    log_calls = [
        call for call in router.calls if call["node"] == "log_analyst"
    ]
    code_calls = [
        call for call in router.calls if call["node"] == "code_analyst"
    ]
    assert log_calls and code_calls
    assert "resolve_stacktrace" not in log_calls[0]["tools"]
    assert "resolve_stacktrace" in code_calls[0]["tools"]
    assert "log_search" not in code_calls[0]["tools"]


async def test_code_analyst_skipped_without_code_services():
    settings = _settings()
    router = RoutingRouter(
        {
            "plan": [_plan_response()],
            "log_analyst": [_log_tool_call(), _text("日志取证小结")],
            "synthesize": [
                LLMResponse(
                    text=json.dumps(
                        {
                            "answer": "日志显示 bank-gateway 超时 [ev-0001]。",
                            "evidence_ids": ["ev-0001"],
                            "confidence": "medium",
                            "follow_ups": [],
                            "missing_evidence": ["code"],
                        },
                        ensure_ascii=False,
                    ),
                    usage=Usage(tokens_in=50, tokens_out=30),
                )
            ],
        }
    )
    deps = _deps(router, settings, code=None)
    graph = build_graph(deps, MemorySaver())
    state = _alert_state(settings, severity="warning")
    state["mode"] = "chat"
    state["incident_id"] = None
    result = await graph.ainvoke(state, run_config("chat-no-code"))
    assert [call["node"] for call in router.calls] == [
        "plan",
        "log_analyst",
        "log_analyst",
        "synthesize",
    ]
    assert result["answer"].evidence_ids == ["ev-0001"]
    assert all(item.id.startswith("ev-") for item in result["evidence"])


async def test_human_review_interrupt_and_resume(
    session_factory, session_scope_factory
):
    _seed_code(session_factory)
    settings = _settings(
        human_review_severity="critical",
    )
    router = RoutingRouter(
        {
            "plan": [_plan_response()],
            "log_analyst": [_log_tool_call(), _text("日志取证完成")],
            "code_analyst": [_code_tool_call(), _text("代码取证完成")],
            "hypotheses": [_hypotheses_response],
            "critic": [_critic_response()],
        }
    )
    code = CodeServices(settings=settings, session_scope=session_scope_factory)
    deps = _deps(router, settings, code=code)
    graph = build_graph(deps, MemorySaver())
    thread_id = "incident:inc-critical"
    first = await graph.ainvoke(
        _alert_state(settings, severity="critical"),
        run_config(thread_id),
    )
    assert "__interrupt__" in first
    interrupt_value = first["__interrupt__"][0].value
    assert interrupt_value["type"] == "human_review"
    assert interrupt_value["incident_id"] == "inc-1"
    snapshot = await final_state(graph, thread_id)
    assert snapshot.interrupts
    assert snapshot.values.get("report") is None

    async for _event in iter_run_events(
        graph,
        Command(
            resume={"decision": "approved", "comment": "确认 a@b.com"}
        ),
        thread_id,
    ):
        pass
    resumed = await final_state(graph, thread_id)
    report = resumed.values["report"]
    assert isinstance(report, IncidentReport)
    assert report.review_decision == "approved"
    assert report.review_comment == "确认 [REDACTED:email]"
    assert report.needs_human is False


async def test_critic_supplement_loop_capped_at_max_rounds():
    settings = _settings(critic_max_rounds=1)
    router = RoutingRouter(
        {
            "plan": [_plan_response()],
            "log_analyst": [
                _log_tool_call(),
                _text("first summary"),
                _text("second summary"),
            ],
            "hypotheses": [_hypotheses_response, _hypotheses_response],
            "critic": [
                _critic_response(needs_more=True, focus=["bank timeout"]),
                _critic_response(needs_more=False),
            ],
        }
    )
    deps = _deps(router, settings, code=None)
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(
        _alert_state(settings, severity="warning"),
        run_config("incident:loop"),
    )
    nodes = [call["node"] for call in router.calls]
    assert nodes.count("plan") == 1
    assert nodes.count("log_analyst") == 3
    assert nodes.count("hypotheses") == 2
    assert nodes.count("critic") == 2
    assert nodes.count("code_analyst") == 0
    assert result["verification_rounds"] == 2
    assert result["needs_more_evidence"] is False
    report = result["report"]
    assert isinstance(report, IncidentReport)
    # 缺少代码证据：置信度封顶 medium 并标注缺失
    assert report.confidence is Confidence.MEDIUM
    assert "code" in report.missing_evidence


async def test_generate_hypotheses_retries_dangling_reference():
    settings = _settings()
    evidence = [
        Evidence(
            id="ev-0001",
            kind=EvidenceKind.LOG,
            source="fake",
            locator="fake:e0",
            excerpt="timeout",
        )
    ]
    bad = LLMResponse(
        text=json.dumps(
            {
                "summary": "s",
                "hypotheses": [
                    {
                        "id": "h1",
                        "title": "t",
                        "mechanism": "m",
                        "evidence_ids": ["ev-9999"],
                        "confidence": "high",
                    }
                ],
                "confidence": "high",
            }
        )
    )
    good = LLMResponse(
        text=json.dumps(
            {
                "summary": "s",
                "hypotheses": [
                    {
                        "id": "h1",
                        "title": "t",
                        "mechanism": "m",
                        "evidence_ids": ["ev-0001"],
                        "confidence": "high",
                    }
                ],
                "confidence": "high",
            }
        )
    )
    router = RoutingRouter({"hypotheses": [bad, good]})
    deps = _deps(router, settings)
    node = make_generate_hypotheses_node(deps)
    state = _alert_state(settings)
    state["evidence"] = evidence
    result = await node(state)
    assert len([c for c in router.calls if c["node"] == "hypotheses"]) == 2
    draft = result["draft"]
    assert draft is not None
    assert draft.hypotheses[0].evidence_ids == ["ev-0001"]
    assert "citation_degraded" not in result["budget"].degraded_flags

    router2 = RoutingRouter({"hypotheses": [bad, bad]})
    node2 = make_generate_hypotheses_node(_deps(router2, settings))
    budget2 = GraphBudget.from_settings(settings)
    budget2.started_at = NOW
    result2 = await node2({**state, "budget": budget2})
    draft2 = result2["draft"]
    assert draft2 is not None
    assert draft2.hypotheses == []
    assert draft2.confidence is Confidence.LOW
    assert "citation_degraded" in result2["budget"].degraded_flags


def test_ground_draft_drops_hypotheses_without_valid_evidence():
    draft = ReportDraft(
        summary="s",
        hypotheses=[
            Hypothesis(
                id="h1",
                title="t1",
                mechanism="m1",
                evidence_ids=["ev-0001", "ev-9999"],
                confidence=Confidence.HIGH,
            ),
            Hypothesis(
                id="h2",
                title="t2",
                mechanism="m2",
                evidence_ids=["ev-9999"],
                confidence=Confidence.HIGH,
            ),
        ],
        confidence=Confidence.HIGH,
    )
    grounded, had_dangling = ground_draft(draft, {"ev-0001"})
    assert had_dangling is True
    assert [item.id for item in grounded.hypotheses] == ["h1"]
    assert grounded.hypotheses[0].evidence_ids == ["ev-0001"]


def test_apply_critiques_and_verify_failure_degrade():
    draft = ReportDraft(
        summary="s",
        hypotheses=[
            Hypothesis(
                id="h1",
                title="t1",
                mechanism="m1",
                evidence_ids=["ev-0001"],
                confidence=Confidence.HIGH,
            ),
            Hypothesis(
                id="h2",
                title="t2",
                mechanism="m2",
                evidence_ids=["ev-0001"],
                confidence=Confidence.MEDIUM,
            ),
            Hypothesis(
                id="h3",
                title="t3",
                mechanism="m3",
                evidence_ids=["ev-0001"],
                confidence=Confidence.LOW,
            ),
        ],
        confidence=Confidence.HIGH,
    )
    critiques = [
        Critique(
            hypothesis_id="h1",
            verdict=CritiqueVerdict.WEAK,
            issues=["缺少变更证据 a@b.com"],
        ),
        Critique(
            hypothesis_id="h2",
            verdict=CritiqueVerdict.REFUTED,
            issues=["存在反证"],
        ),
        Critique(
            hypothesis_id="h3",
            verdict=CritiqueVerdict.SUPPORTED,
        ),
    ]
    updated = apply_critiques(draft, critiques)
    confidences = {item.id: item.confidence for item in updated.hypotheses}
    assert confidences == {
        "h1": Confidence.MEDIUM,
        "h2": Confidence.LOW,
        "h3": Confidence.LOW,
    }
    h1 = updated.hypotheses[0]
    assert h1.verification
    assert "a@b.com" not in h1.verification[-1]
    assert "[REDACTED:email]" in h1.verification[-1]

    async def run_verify():
        settings = _settings()
        router = RoutingRouter({"critic": [LLMError("critic down")]})
        node = make_verify_hypotheses_node(_deps(router, settings))
        state = _alert_state(settings)
        state["evidence"] = [
            Evidence(
                id="ev-0001",
                kind=EvidenceKind.LOG,
                source="fake",
                locator="fake:e0",
                excerpt="timeout",
            )
        ]
        state["draft"] = draft
        return await node(state)

    import asyncio

    result = asyncio.run(run_verify())
    assert result["critiques"] == []
    assert result["needs_more_evidence"] is False
    assert result["verification_rounds"] == 1
    assert "critic_degraded" in result["budget"].degraded_flags
    assert result["draft"] is draft


def test_merge_evidence_dedupes_sorts_and_renumbers():
    items = [
        Evidence(
            id="code-0001",
            kind=EvidenceKind.CODE,
            source="repo",
            locator="repo@a:src/a.py:1",
            excerpt="code",
        ),
        Evidence(
            id="ev-0002",
            kind=EvidenceKind.LOG,
            source="fake",
            locator="fake:e0",
            excerpt="log",
        ),
        Evidence(
            id="ev-0001",
            kind=EvidenceKind.LOG,
            source="fake",
            locator="fake:e0",
            excerpt="dup",
        ),
    ]
    merged = merge_evidence_items(items)
    assert [(item.id, item.kind, item.excerpt) for item in merged] == [
        ("ev-0001", EvidenceKind.LOG, "log"),
        ("ev-0002", EvidenceKind.CODE, "code"),
    ]


def test_build_incident_report_caps_and_review_rules():
    log = Evidence(
        id="ev-0001",
        kind=EvidenceKind.LOG,
        source="fake",
        locator="fake:e0",
        excerpt="timeout",
    )
    code = Evidence(
        id="ev-0002",
        kind=EvidenceKind.CODE,
        source="repo",
        locator="repo@a:src/a.py:1",
        excerpt="code",
    )
    draft = ReportDraft(
        summary="根因 a@b.com",
        hypotheses=[
            Hypothesis(
                id="h1",
                title="t",
                mechanism="m",
                evidence_ids=["ev-0001", "ev-9999", "ev-0002"],
                confidence=Confidence.HIGH,
            )
        ],
        impact="impact",
        suggested_actions=["action"],
        confidence=Confidence.HIGH,
    )

    def state(evidence, *, flags=(), draft_value=draft, review=None):
        budget = GraphBudget.from_settings(_settings())
        budget.degraded_flags.extend(flags)
        return {
            "mode": "alert",
            "evidence": evidence,
            "draft": draft_value,
            "budget": budget,
            "review": review,
        }

    full = build_incident_report(state([log, code]), model="m")
    assert full.confidence is Confidence.HIGH
    assert full.needs_human is False
    assert full.missing_evidence == []
    assert full.summary == "根因 [REDACTED:email]"
    assert full.hypotheses[0].evidence_ids == ["ev-0001", "ev-0002"]
    assert full.dangling_evidence_ids() == []

    no_code = build_incident_report(state([log]))
    assert no_code.confidence is Confidence.MEDIUM
    assert "code" in no_code.missing_evidence
    assert no_code.needs_human is True

    no_log = build_incident_report(state([code]))
    assert no_log.confidence is Confidence.LOW
    assert "log" in no_log.missing_evidence

    mismatch = build_incident_report(
        state([log, code], flags=["version_mismatch"])
    )
    assert mismatch.confidence is Confidence.MEDIUM
    assert "code_version_mismatch" in mismatch.missing_evidence

    degraded = build_incident_report(state([log, code], draft_value=None))
    assert degraded.confidence is Confidence.LOW
    assert degraded.hypotheses == []
    assert "hypotheses" in degraded.missing_evidence
    assert "自动根因报告生成不可用" in degraded.summary

    approved = build_incident_report(
        state(
            [log, code],
            review={"decision": "approved", "comment": "ok"},
        )
    )
    assert approved.review_decision == "approved"
    assert approved.needs_human is False
    rejected = build_incident_report(
        state(
            [log, code],
            review={"decision": "rejected", "comment": "no"},
        )
    )
    assert rejected.review_decision == "rejected"
    assert rejected.needs_human is True
