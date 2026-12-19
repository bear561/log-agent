# -*- coding: utf-8 -*-
"""
@File    : tests/graph/test_p5_faults.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 故障注入测试：LLM 限流/不可用、日志源超时、代码缺失与 Critic 失败均产出降级报告
"""

from __future__ import annotations

from datetime import timedelta

from langgraph.checkpoint.memory import MemorySaver

from logagent.config import Settings
from logagent.eval.router import EvalRouter
from logagent.eval.runner import EVAL_NOW as NOW
from logagent.graph import BudgetState, GraphDeps, build_graph, run_config
from logagent.llm.base import LLMRateLimitedError
from logagent.models.incident import (
    AlertPayload,
    Confidence,
    EvidenceKind,
    IncidentReport,
)
from logagent.models.log import LogEvent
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

PROD = "a" * 40
PY_STACK = (
    "Traceback (most recent call last):\n"
    '  File "src/pay.py", line 2, in charge\n'
    "TimeoutError: bank gateway timeout\n"
)


class RateLimitedRouter:
    async def complete(self, tier, messages, **kwargs):
        del tier, messages, kwargs
        raise LLMRateLimitedError("429 rate limited")

    def model_for(self, tier: str) -> str:
        del tier
        return "m"

    async def aclose(self) -> None:
        return None


class TimeoutSource(FakeSource):
    async def search(self, query):
        del query
        raise TimeoutError("injected log source timeout")


def _settings(**over) -> Settings:
    base = {
        "environment": "test",
        "llm_api_key": "k",
        "llm_model": "m",
        "checkpointer": "memory",
        "human_review_severity": "never",
        "critic_max_rounds": 1,
        "embedding_provider": "none",
        "fake_source_enabled": False,
    }
    base.update(over)
    return Settings(_env_file=None, **base)


def _log_events() -> list[LogEvent]:
    return [
        LogEvent(
            id="log-1",
            ts=NOW - timedelta(minutes=5),
            service="payment-api",
            level="error",
            message="payment failed: bank gateway timeout",
        )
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
                    "owners": ["@pay"],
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


def _state(settings: Settings, *, annotations=None) -> dict:
    alert = AlertPayload(
        source="eval",
        name="HighErrorRate",
        severity="warning",
        service="payment-api",
        labels={"service": "payment-api"},
        annotations=annotations
        if annotations is not None
        else {"summary": "bank gateway timeout", "stacktrace": PY_STACK},
        starts_at=NOW - timedelta(minutes=30),
    )
    budget = BudgetState.from_settings(settings)
    budget.started_at = NOW
    return {
        "run_id": "fault-run",
        "tenant_id": "t1",
        "mode": "alert",
        "incident_id": "inc-fault",
        "question": "HighErrorRate payment-api",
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


async def _run(
    settings: Settings,
    *,
    router,
    sources: SourceRegistry,
    code=None,
    annotations=None,
) -> dict:
    deps = GraphDeps(
        router=router,
        sources=sources,
        settings=settings,
        now=lambda: NOW,
        code=code,
    )
    graph = build_graph(deps, MemorySaver())
    return await graph.ainvoke(
        _state(settings, annotations=annotations),
        run_config("fault:test"),
    )


def _normal_sources() -> SourceRegistry:
    return SourceRegistry([FakeSource(events=_log_events(), name="eval")])


async def test_llm_rate_limited_all_calls_still_produce_degraded_report():
    settings = _settings()
    result = await _run(
        settings,
        router=RateLimitedRouter(),
        sources=SourceRegistry(),
        code=None,
    )
    report = result["report"]
    assert isinstance(report, IncidentReport)
    assert report.confidence is Confidence.LOW
    assert report.dangling_evidence_ids() == []
    assert {"hypotheses", "log", "code"} <= set(report.missing_evidence)
    assert "自动根因报告生成不可用" in report.summary
    assert "llm_unavailable" in result["budget"].degraded_flags


async def test_log_source_timeout_with_code_evidence_caps_confidence_low(
    session_factory, session_scope_factory
):
    _seed_code(session_factory)
    settings = _settings()
    code = CodeServices(settings=settings, session_scope=session_scope_factory)
    sources = SourceRegistry(
        [TimeoutSource(events=_log_events(), name="eval")]
    )
    result = await _run(
        settings,
        router=EvalRouter(NOW),
        sources=sources,
        code=code,
    )
    report = result["report"]
    assert isinstance(report, IncidentReport)
    kinds = {item.kind for item in report.evidence}
    assert EvidenceKind.CODE in kinds
    assert EvidenceKind.LOG not in kinds
    assert report.confidence is Confidence.LOW
    assert "log" in report.missing_evidence
    assert report.dangling_evidence_ids() == []
    assert report.hypotheses and all(
        item.evidence_ids for item in report.hypotheses
    )


async def test_code_unavailable_caps_confidence_medium(
    session_factory, session_scope_factory
):
    settings = _settings()
    result = await _run(
        settings,
        router=EvalRouter(NOW),
        sources=_normal_sources(),
        code=None,
    )
    report = result["report"]
    assert isinstance(report, IncidentReport)
    kinds = {item.kind for item in report.evidence}
    assert EvidenceKind.LOG in kinds
    assert EvidenceKind.CODE not in kinds
    assert report.confidence is Confidence.MEDIUM
    assert "code" in report.missing_evidence
    assert report.dangling_evidence_ids() == []


async def test_code_index_missing_marks_code_degraded_and_caps_medium(
    session_factory, session_scope_factory
):
    settings = _settings()
    code = CodeServices(settings=settings, session_scope=session_scope_factory)
    result = await _run(
        settings,
        router=EvalRouter(NOW),
        sources=_normal_sources(),
        code=code,
    )
    report = result["report"]
    assert isinstance(report, IncidentReport)
    assert {item.kind for item in report.evidence} == {
        EvidenceKind.LOG
    }
    assert report.confidence is Confidence.MEDIUM
    assert "code" in report.missing_evidence
    assert "code_degraded" in result["budget"].degraded_flags
    assert report.dangling_evidence_ids() == []


async def test_critic_failure_caps_confidence_and_marks_missing(
    session_factory, session_scope_factory
):
    _seed_code(session_factory)
    settings = _settings()
    code = CodeServices(settings=settings, session_scope=session_scope_factory)
    result = await _run(
        settings,
        router=EvalRouter(NOW, fail_nodes={"critic"}),
        sources=_normal_sources(),
        code=code,
    )
    report = result["report"]
    assert isinstance(report, IncidentReport)
    assert report.confidence is Confidence.MEDIUM
    assert "critic_verification" in report.missing_evidence
    assert "critic_degraded" in result["budget"].degraded_flags
    assert report.dangling_evidence_ids() == []


async def test_hypotheses_failure_produces_degraded_report(
    session_factory, session_scope_factory
):
    _seed_code(session_factory)
    settings = _settings()
    code = CodeServices(settings=settings, session_scope=session_scope_factory)
    result = await _run(
        settings,
        router=EvalRouter(NOW, fail_nodes={"hypotheses"}),
        sources=_normal_sources(),
        code=code,
    )
    report = result["report"]
    assert isinstance(report, IncidentReport)
    assert report.confidence is Confidence.LOW
    assert "hypotheses" in report.missing_evidence
    assert report.hypotheses == []
    assert report.dangling_evidence_ids() == []
    assert report.evidence
