# -*- coding: utf-8 -*-
"""
@File    : tests/graph/test_p7b_knowledge_graph.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7b 知识图测试：knowledge_analyst 并行取证、证据合并与默认跳过行为
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

from langgraph.checkpoint.memory import MemorySaver

from logagent.config import Settings
from logagent.graph import BudgetState, GraphDeps, build_graph, run_config
from logagent.knowledge.services import KnowledgeServices
from logagent.llm.base import LLMResponse, ToolCall, Usage
from logagent.models.incident import (
    AlertPayload,
    Confidence,
    EvidenceKind,
    IncidentReport,
)
from logagent.sources.registry import SourceRegistry

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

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
        self.calls: list[str] = []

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
        self.calls.append(node)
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


def _hypotheses_response(messages) -> LLMResponse:
    user = messages[-1].content
    pairs = re.findall(r"\[(ev-\d+)\] kind=(\w+)", user)
    cited = [
        evidence_id
        for evidence_id, kind in pairs
        if kind == "knowledge"
    ][:1]
    if not cited and pairs:
        cited = [pairs[0][0]]
    hypotheses = []
    if cited:
        refs = " ".join(f"[{item}]" for item in cited)
        hypotheses.append(
            {
                "id": "h1",
                "title": "runbook 命中",
                "mechanism": f"runbook 证据 {refs} 指向超时处置",
                "category": "unknown",
                "evidence_ids": cited,
                "confidence": "high",
                "verification": [],
            }
        )
    payload = {
        "summary": "综合知识证据形成假设" if hypotheses else "证据不足",
        "hypotheses": hypotheses,
        "impact": "",
        "suggested_actions": ["按 runbook 处置"],
        "confidence": "high" if hypotheses else "low",
        "missing_evidence": [],
    }
    return LLMResponse(
        text=json.dumps(payload, ensure_ascii=False),
        usage=Usage(tokens_in=20, tokens_out=10),
    )


def _critic_response(messages) -> LLMResponse:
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
            "needs_more_evidence": False,
            "suggested_query": None,
        }
        for item in hypotheses
    ]
    return LLMResponse(
        text=json.dumps(
            {"critiques": critiques, "needs_more_evidence": False}
        ),
        usage=Usage(tokens_in=10, tokens_out=5),
    )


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
        "run_id": "run-p7b",
        "tenant_id": "t1",
        "mode": "alert",
        "incident_id": "inc-p7b",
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


def _write_runbook(tmp_path) -> None:
    directory = tmp_path / "runbooks" / "t1"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "payment.md").write_text(
        "# Payment Runbook\n\n## Timeout\nbank gateway timeout: retry and open circuit breaker.\n",
        encoding="utf-8",
    )


async def test_knowledge_analyst_parallel_evidence_merged_into_report(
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
            "log_analyst": [_text("日志取证未命中")],
            "knowledge_analyst": [
                LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="k1",
                            name="runbook_search",
                            arguments={
                                "query": "bank gateway timeout",
                                "service": "payment-api",
                                "limit": 3,
                            },
                        )
                    ],
                    usage=Usage(tokens_in=10, tokens_out=5),
                ),
                _text("runbook 取证完成 [knowledge-0001]"),
            ],
            "hypotheses": [_hypotheses_response],
            "critic": [_critic_response],
        }
    )
    deps = GraphDeps(
        router=router,
        sources=SourceRegistry(),
        settings=settings,
        now=lambda: NOW,
        code=None,
        knowledge=knowledge,
    )
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(
        _alert_state(settings), run_config("p7b:knowledge")
    )
    report = result["report"]
    assert isinstance(report, IncidentReport)
    knowledge_evidence = [
        item
        for item in report.evidence
        if item.kind is EvidenceKind.KNOWLEDGE
    ]
    assert knowledge_evidence
    assert knowledge_evidence[0].locator.startswith("runbook:payment.md:")
    assert report.dangling_evidence_ids() == []
    assert report.hypotheses
    assert knowledge_evidence[0].id in report.hypotheses[0].evidence_ids
    # 无日志/代码证据：置信度封顶 low 并标注缺失
    assert report.confidence is Confidence.LOW
    assert {"log", "code"} <= set(report.missing_evidence)
    assert "knowledge_analyst" in router.calls


async def test_knowledge_analyst_skipped_without_configuration(tmp_path):
    settings = _settings(tmp_path)
    router = RoutingRouter(
        {
            "plan": [_plan_response()],
            "log_analyst": [_text("日志取证未命中")],
            "hypotheses": [_hypotheses_response],
            "critic": [_critic_response],
        }
    )
    deps = GraphDeps(
        router=router,
        sources=SourceRegistry(),
        settings=settings,
        now=lambda: NOW,
        code=None,
        knowledge=None,
    )
    graph = build_graph(deps, MemorySaver())
    result = await graph.ainvoke(
        _alert_state(settings), run_config("p7b:no-knowledge")
    )
    assert "knowledge_analyst" not in router.calls
    assert result["report"] is not None
    assert all(
        item.kind is not EvidenceKind.KNOWLEDGE
        for item in result["report"].evidence
    )
