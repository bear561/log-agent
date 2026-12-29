# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_incident_analysis.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P4 告警分析测试：告警状态构造、报告持久化/状态机与 worker 分析与复核恢复
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from langgraph.checkpoint.memory import MemorySaver

from logagent.config import Settings
from logagent.incidents.analysis import (
    alert_from_incident,
    build_alert_state,
    save_incident_report,
)
from logagent.llm.base import LLMResponse, Usage
from logagent.models.alert import IncidentStatus
from logagent.models.incident import (
    Confidence,
    Evidence,
    EvidenceKind,
    IncidentReport,
)
from logagent.storage.models import (
    AuditLog,
    Incident,
    IncidentEvidence,
)
from logagent.utils.time import utcnow
from logagent.worker import analysis as worker_analysis

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def _incident(
    session,
    *,
    tenant="t1",
    status="analyzing",
    severity="warning",
    title="HighErrorRate payment-api",
):
    incident = Incident(
        tenant_id=tenant,
        fingerprint="f" * 40,
        title=title,
        service="payment-api",
        status=status,
        severity=severity,
        window_start=NOW - timedelta(minutes=30),
        window_end=NOW,
        last_seen_at=NOW,
        alert_name="HighErrorRate",
        source="alertmanager",
        labels={"service": "payment-api"},
        annotations={"summary": "payment timeout"},
        raw_alert={"status": "firing"},
    )
    session.add(incident)
    session.commit()
    return incident


def _report(*, evidence_count=1, review=None):
    evidence = [
        Evidence(
            id=f"ev-{index:04d}",
            kind=EvidenceKind.LOG,
            source="fake",
            locator=f"fake:e{index}",
            excerpt="timeout",
            query="q",
        )
        for index in range(1, evidence_count + 1)
    ]
    return IncidentReport(
        summary="根因摘要",
        hypotheses=[],
        confidence=Confidence.LOW,
        evidence=evidence,
        missing_evidence=["code"],
        prompt_version="v20261225",
        model="m",
        review_decision=review,
    )


def test_alert_from_incident_and_build_alert_state(session_factory):
    from logagent.graph.budget import BudgetState

    with session_factory() as session:
        incident = _incident(session, status="open")
        alert = alert_from_incident(incident)
        assert alert.source == "alertmanager"
        assert alert.name == "HighErrorRate"
        assert alert.service == "payment-api"
        assert alert.severity == "warning"
        assert alert.starts_at == NOW - timedelta(minutes=30)
        assert alert.annotations == {"summary": "payment timeout"}
        state = build_alert_state(
            incident, budget=BudgetState.from_settings(Settings(_env_file=None))
        )
    assert state["mode"] == "alert"
    assert state["tenant_id"] == "t1"
    assert state["incident_id"] == incident.id
    assert state["service"] == "payment-api"
    assert state["alert"].name == "HighErrorRate"
    assert state["since"] == (NOW - timedelta(minutes=30)).isoformat()
    assert state["evidence"] == [] and state["pending_evidence"] == []


def test_save_report_draft_then_finalize_replaces_evidence_and_audits(
    session_factory,
):
    with session_factory() as session:
        incident = _incident(session, status="analyzing")
        session.add(
            IncidentEvidence(
                tenant_id="t1",
                incident_id=incident.id,
                kind="log",
                source="old",
                locator="old:1",
                excerpt="old",
            )
        )
        session.commit()

        draft = _report(evidence_count=2)
        save_incident_report(
            session, incident, draft, transition_to_analyzed=False
        )
        session.commit()
        assert incident.status == IncidentStatus.ANALYZING.value
        assert incident.report["summary"] == "根因摘要"
        rows = (
            session.query(IncidentEvidence)
            .filter(IncidentEvidence.incident_id == incident.id)
            .all()
        )
        assert [row.locator for row in rows] == ["fake:e1", "fake:e2"]
        actions = [row.action for row in session.query(AuditLog)]
        assert "incident.pending_review" in actions
        assert "incident.analyzed" not in actions

        final = _report(evidence_count=1, review="approved")
        save_incident_report(
            session, incident, final, transition_to_analyzed=True
        )
        session.commit()
        assert incident.status == IncidentStatus.ANALYZED.value
        assert incident.report["review_decision"] == "approved"
        rows = (
            session.query(IncidentEvidence)
            .filter(IncidentEvidence.incident_id == incident.id)
            .all()
        )
        assert [row.locator for row in rows] == ["fake:e1"]
        actions = [row.action for row in session.query(AuditLog)]
        assert actions.count("incident.analyzed") == 1


def test_save_report_handles_open_and_closed_incidents(session_factory):
    with session_factory() as session:
        open_incident = _incident(session, status="open")
        save_incident_report(
            session,
            open_incident,
            _report(),
            transition_to_analyzed=True,
        )
        session.commit()
        assert open_incident.status == IncidentStatus.ANALYZED.value
        actions = [
            row.action
            for row in session.query(AuditLog).filter(
                AuditLog.resource_id == open_incident.id
            )
        ]
        assert "incident.analyzing_started" in actions
        assert "incident.analyzed" in actions

        closed = _incident(session, status="closed", title="closed")
        save_incident_report(
            session, closed, _report(), transition_to_analyzed=True
        )
        session.commit()
        assert closed.status == IncidentStatus.CLOSED.value
        actions = [
            row.action
            for row in session.query(AuditLog).filter(
                AuditLog.resource_id == closed.id
            )
        ]
        assert "incident.analysis_report_saved" in actions
        assert "incident.analyzed" not in actions


# ---- worker 端到端（脚本化 router + 内存检查点） ----


def _prompt_node(system: str) -> str:
    for needle, node in [
        ("规划器", "plan"),
        ("日志取证分析员", "log_analyst"),
        ("代码取证分析员", "code_analyst"),
        ("知识取证分析员", "knowledge_analyst"),
        ("根因假设审查员", "critic"),
        ("根因分析员", "hypotheses"),
    ]:
        if needle in system:
            return node
    raise AssertionError(system[:60])


class _WorkerRouter:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.queues = {
            "plan": [
                LLMResponse(
                    text=json.dumps(
                        {
                            "objective": "排查告警",
                            "start": (now - timedelta(hours=2)).isoformat(),
                            "end": now.isoformat(),
                            "services": ["payment-api"],
                            "keywords": ["timeout"],
                        }
                    ),
                    usage=Usage(tokens_in=10, tokens_out=5),
                )
            ],
            "log_analyst": [
                LLMResponse(
                    text="日志取证未发现错误日志。",
                    usage=Usage(tokens_in=10, tokens_out=5),
                )
            ],
            "code_analyst": [
                LLMResponse(
                    text="无仓库映射，代码取证降级。",
                    usage=Usage(tokens_in=10, tokens_out=5),
                )
            ],
            "knowledge_analyst": [
                LLMResponse(
                    text="未找到相关 runbook 与历史案例。",
                    usage=Usage(tokens_in=10, tokens_out=5),
                )
            ],
            "hypotheses": [
                LLMResponse(
                    text=json.dumps(
                        {
                            "summary": "草稿摘要",
                            "hypotheses": [],
                            "impact": "",
                            "suggested_actions": ["检查日志源"],
                            "confidence": "low",
                            "missing_evidence": ["log", "code"],
                        },
                        ensure_ascii=False,
                    ),
                    usage=Usage(tokens_in=20, tokens_out=10),
                )
            ],
            "critic": [
                LLMResponse(
                    text=json.dumps(
                        {"critiques": [], "needs_more_evidence": False}
                    ),
                    usage=Usage(tokens_in=20, tokens_out=10),
                )
            ],
        }
        self.calls: list[str] = []

    async def complete(
        self,
        tier,
        messages,
        *,
        tools=None,
        max_tokens=16000,
        json_mode=False,
    ):
        node = _prompt_node(messages[0].content)
        self.calls.append(node)
        queue = self.queues.get(node) or []
        if not queue:
            raise AssertionError(f"no response for {node}")
        return queue.pop(0)

    def model_for(self, tier: str) -> str:
        return "m"

    async def aclose(self) -> None:
        return None


def _patch_worker(monkeypatch, session_scope_factory, settings, router):
    monkeypatch.setattr(worker_analysis, "get_settings", lambda: settings)
    monkeypatch.setattr(
        worker_analysis, "session_scope", session_scope_factory
    )
    monkeypatch.setattr(
        worker_analysis, "ModelRouter", lambda _settings: router
    )
    saver = MemorySaver()

    @asynccontextmanager
    async def fake_checkpointer(_settings):
        yield saver

    monkeypatch.setattr(
        worker_analysis, "make_checkpointer", fake_checkpointer
    )
    return saver


def _worker_settings(**over) -> Settings:
    base = Settings(
        _env_file=None,
        environment="test",
        llm_api_key="k",
        llm_model="m",
        checkpointer="memory",
        human_review_severity="never",
    )
    return base.model_copy(update=over)


def test_worker_analyze_incident_persists_report(
    session_factory, session_scope_factory, monkeypatch
):
    now = utcnow()
    with session_factory() as session:
        incident = _incident(session, status="open")
        incident.window_start = now - timedelta(minutes=30)
        incident.window_end = now
        session.commit()
        incident_id = incident.id
    settings = _worker_settings()
    router = _WorkerRouter(now)
    _patch_worker(monkeypatch, session_scope_factory, settings, router)

    import asyncio

    asyncio.run(worker_analysis.analyze_incident({}, "t1", incident_id))

    with session_factory() as session:
        row = session.get(Incident, incident_id)
        assert row is not None
        assert row.status == IncidentStatus.ANALYZED.value
        assert row.report is not None
        assert row.report["summary"] == "草稿摘要"
        assert row.report["confidence"] == "low"
        assert row.report["prompt_version"] == "v20261225"
        assert row.report["model"] == "m"
        assert "log" in row.report["missing_evidence"]
        assert "code" in row.report["missing_evidence"]
        actions = [entry.action for entry in session.query(AuditLog)]
        assert "incident.analyzed" in actions
    assert set(router.calls) == {
        "plan",
        "log_analyst",
        "code_analyst",
        "knowledge_analyst",
        "hypotheses",
        "critic",
    }


def test_worker_human_review_interrupt_then_resume(
    session_factory, session_scope_factory, monkeypatch
):
    now = utcnow()
    with session_factory() as session:
        incident = _incident(session, status="open", severity="critical")
        incident.window_start = now - timedelta(minutes=30)
        incident.window_end = now
        session.commit()
        incident_id = incident.id
    settings = _worker_settings(human_review_severity="critical")
    router = _WorkerRouter(now)
    _patch_worker(monkeypatch, session_scope_factory, settings, router)

    import asyncio

    asyncio.run(worker_analysis.analyze_incident({}, "t1", incident_id))
    with session_factory() as session:
        row = session.get(Incident, incident_id)
        assert row is not None
        assert row.status == IncidentStatus.ANALYZING.value
        assert row.report is not None
        assert row.report["needs_human"] is True
        actions = [entry.action for entry in session.query(AuditLog)]
        assert "incident.pending_review" in actions
        assert "incident.analyzed" not in actions

    asyncio.run(
        worker_analysis.resume_incident_review(
            {}, "t1", incident_id, "approved", "确认 e@f.com"
        )
    )
    with session_factory() as session:
        row = session.get(Incident, incident_id)
        assert row is not None
        assert row.status == IncidentStatus.ANALYZED.value
        assert row.report["review_decision"] == "approved"
        assert row.report["review_comment"] == "确认 [REDACTED:email]"
        actions = [entry.action for entry in session.query(AuditLog)]
        assert "incident.analyzed" in actions


def test_delete_thread_clears_checkpoint_for_fresh_analysis():
    class Saver:
        def __init__(self) -> None:
            self.deleted: list[str] = []

        async def adelete_thread(self, thread_id: str) -> None:
            self.deleted.append(thread_id)

    saver = Saver()
    import asyncio

    asyncio.run(
        worker_analysis._delete_thread(saver, "incident:inc-1")
    )
    assert saver.deleted == ["incident:inc-1"]


def test_worker_retry_after_completion_reuses_checkpoint(
    session_factory, session_scope_factory, monkeypatch
):
    """图已跑完但结果未落库后的任务重试：复用检查点，不重跑、不合并旧证据。"""
    now = utcnow()
    with session_factory() as session:
        incident = _incident(session, status="open")
        incident.window_start = now - timedelta(minutes=30)
        incident.window_end = now
        session.commit()
        incident_id = incident.id
    settings = _worker_settings()
    router = _WorkerRouter(now)
    _patch_worker(monkeypatch, session_scope_factory, settings, router)

    import asyncio

    asyncio.run(worker_analysis.analyze_incident({}, "t1", incident_id))
    calls_after_first = len(router.calls)

    # 模拟重试（job_try=2）：脚本化 router 已无剩余响应，重跑会直接失败。
    asyncio.run(
        worker_analysis.analyze_incident({"job_try": 2}, "t1", incident_id)
    )

    assert len(router.calls) == calls_after_first
    with session_factory() as session:
        row = session.get(Incident, incident_id)
        assert row is not None
        assert row.status == IncidentStatus.ANALYZED.value
        assert row.report["summary"] == "草稿摘要"


def test_worker_settings_registers_analysis_jobs():
    from logagent.worker.main import WorkerSettings

    names = {func.__name__ for func in WorkerSettings.functions}
    assert {"analyze_incident", "resume_incident_review"} <= names
