# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_p4_models.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P4 模型/配置/序列化测试：报告草稿、Critic、人工确认字段与提示词版本
"""

from __future__ import annotations

from logagent.config import Settings
from logagent.graph.checkpointer import build_serializer
from logagent.graph.deps import GraphDeps
from logagent.models.agent import CriticOutput, ReportDraft
from logagent.models.incident import (
    Confidence,
    Critique,
    CritiqueVerdict,
    Evidence,
    EvidenceKind,
    Hypothesis,
    HypothesisCategory,
    IncidentReport,
)
from logagent.prompts import PROMPT_VERSION, load_prompt
from logagent.sources.registry import SourceRegistry
from logagent.tools.base import ToolContext


def test_p4_settings_defaults(monkeypatch):
    for key in ("CRITIC_MAX_ROUNDS", "HUMAN_REVIEW_SEVERITY"):
        monkeypatch.delenv(f"LOGAGENT_{key}", raising=False)
    settings = Settings(_env_file=None)
    assert settings.critic_max_rounds == 1
    assert settings.human_review_severity == "critical"


def test_report_draft_and_critic_models_and_report_review_fields():
    draft = ReportDraft(
        summary="根因摘要",
        hypotheses=[
            Hypothesis(
                id="h1",
                title="charge 超时",
                mechanism="调用 bank gateway 超时 [ev-0001]",
                category=HypothesisCategory.CODE_DEFECT,
                evidence_ids=["ev-0001"],
                confidence=Confidence.HIGH,
            )
        ],
        impact="支付失败",
        suggested_actions=["检查网关"],
        confidence=Confidence.HIGH,
        missing_evidence=["change"],
    )
    assert draft.hypotheses[0].category is HypothesisCategory.CODE_DEFECT
    output = CriticOutput(
        critiques=[
            Critique(
                hypothesis_id="h1",
                verdict=CritiqueVerdict.WEAK,
                issues=["缺少变更证据"],
                needs_more_evidence=True,
                suggested_query="recent_changes",
            )
        ],
        needs_more_evidence=True,
        focus=["bank gateway"],
    )
    assert output.critiques[0].verdict is CritiqueVerdict.WEAK
    report = IncidentReport(
        summary="s",
        review_decision="approved",
        review_comment="确认",
    )
    assert report.review_decision == "approved"
    assert report.review_comment == "确认"


def test_evidence_prefix_and_tool_registries():
    ctx_default = ToolContext(
        tenant_id="t1",
        registry=SourceRegistry(),
        settings=Settings(_env_file=None),
    )
    ctx_code = ToolContext(
        tenant_id="t1",
        registry=SourceRegistry(),
        settings=Settings(_env_file=None),
        evidence_prefix="code",
    )
    assert ctx_default.new_evidence_id() == "ev-0001"
    assert ctx_code.new_evidence_id() == "code-0001"
    assert ctx_code.new_evidence_id() == "code-0002"

    deps = GraphDeps(
        router=None,  # type: ignore[arg-type]
        sources=SourceRegistry(),
        settings=Settings(_env_file=None),
    )
    assert {
        spec.name for spec in deps.code_tool_registry().specs()
    } == {
        "resolve_stacktrace",
        "code_search",
        "symbol_lookup",
        "read_code",
        "recent_changes",
        "blame",
        "owners",
        "related_tests",
    }
    assert "code_search" not in {
        spec.name for spec in deps.tool_registry().specs()
    }


def test_checkpoint_serializer_roundtrips_p4_types():
    serde = build_serializer()
    payload = {
        "draft": ReportDraft(
            summary="x",
            hypotheses=[
                Hypothesis(
                    id="h1",
                    title="t",
                    mechanism="m",
                    evidence_ids=["ev-0001"],
                    confidence=Confidence.MEDIUM,
                )
            ],
            confidence=Confidence.MEDIUM,
        ),
        "critiques": [
            Critique(
                hypothesis_id="h1",
                verdict=CritiqueVerdict.SUPPORTED,
            )
        ],
        "review": {"decision": "approved", "comment": "ok"},
        "verification_rounds": 1,
    }
    restored = serde.loads_typed(serde.dumps_typed(payload))
    assert isinstance(restored["draft"], ReportDraft)
    assert isinstance(restored["draft"].hypotheses[0], Hypothesis)
    assert restored["draft"].confidence is Confidence.MEDIUM
    assert isinstance(restored["critiques"][0], Critique)
    assert restored["critiques"][0].verdict is CritiqueVerdict.SUPPORTED
    assert restored["review"]["decision"] == "approved"


def test_prompt_version_and_new_prompts_load():
    assert PROMPT_VERSION == "v20261219"
    for name in (
        "plan",
        "log_analyst",
        "code_analyst",
        "synthesize",
        "hypotheses",
        "critic",
    ):
        text = load_prompt(name)
        assert text.strip()
    assert "不可信" in load_prompt("code_analyst")
    assert "hypotheses" in load_prompt("hypotheses")
    assert "critiques" in load_prompt("critic")


def test_evidence_kind_defaults_stay_json_friendly():
    item = Evidence(
        id="ev-0001",
        kind=EvidenceKind.CODE,
        source="acme/pay",
        locator="acme/pay@a:src/pay.py:1",
        excerpt="def charge():\n    pass",
    )
    assert item.model_dump(mode="json")["kind"] == "code"
