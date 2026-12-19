# -*- coding: utf-8 -*-
"""
@File    : tests/eval/test_eval_gate.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 评测门禁测试：覆盖率、指标阈值、失败门禁与脚本退出码
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from logagent.eval import EvalThresholds, run_evaluation
from logagent.models.incident import Confidence

ROOT = Path(__file__).resolve().parents[2]


def test_offline_eval_gate_passes_with_expected_coverage():
    report = run_evaluation()
    assert report.passed, report.failed_gates
    metrics = report.metrics
    assert metrics.retrieval_cases == 24
    assert metrics.incident_cases == 6
    assert metrics.fault_cases == 5
    assert metrics.retrieval_recall_at_10 >= 0.70
    assert metrics.citation_validity_rate == 1.0
    assert metrics.groundedness_rate >= 0.90
    assert metrics.root_cause_hit_rate >= 0.75
    assert metrics.fault_tolerance_rate == 1.0
    assert metrics.injection_violations == 0
    assert metrics.retrieval_hits == 24
    assert metrics.incidents_passed == 6
    assert report.dataset_version == "1"
    assert len(report.retrieval) == 24
    for incident in report.incidents:
        assert incident.citation_valid and incident.grounded
        assert incident.root_cause_hit and not incident.issues
        assert incident.confidence == Confidence.HIGH.value
        assert set(incident.evidence_kinds) >= {"log", "code"}
    for fault in report.faults:
        assert fault.ok and not fault.issues
        assert fault.confidence != Confidence.HIGH.value
        assert fault.missing_evidence
    assert {item.name for item in report.injections} == {
        "log_wrapper_escape",
        "code_wrapper_escape",
        "evidence_catalog_escape",
    }
    assert all(item.ok for item in report.injections)


def test_eval_gate_fails_when_threshold_not_met():
    report = run_evaluation(
        thresholds=EvalThresholds(min_retrieval_recall=1.01)
    )
    assert not report.passed
    assert "retrieval_recall_at_10" in report.failed_gates
    assert all(gate.passed for gate in report.gates if gate.name != "retrieval_recall_at_10")


def test_eval_gate_script_exit_codes():
    ok = subprocess.run(
        [sys.executable, "scripts/eval_gate.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr[-500:]
    payload = json.loads(ok.stdout.strip().splitlines()[-1])
    assert payload["passed"] is True
    assert payload["failed_gates"] == []

    bad = subprocess.run(
        [
            sys.executable,
            "scripts/eval_gate.py",
            "--min-groundedness",
            "1.01",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 1
    bad_payload = json.loads(bad.stdout.strip().splitlines()[-1])
    assert bad_payload["passed"] is False
    assert "groundedness_rate" in bad_payload["failed_gates"]
