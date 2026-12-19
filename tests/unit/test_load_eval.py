# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_load_eval.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 负载回放测试：去重率、事故数、延迟分位与门禁
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from logagent.eval.load import run_alert_load

ROOT = Path(__file__).resolve().parents[2]


def test_run_alert_load_small_dedupes_and_meets_gates():
    report = run_alert_load(
        alerts=100, groups=10, min_dedupe=0.9, max_p95_ms=5000.0
    )
    assert report.alerts == 100
    assert report.created == 10
    assert report.deduped == 90
    assert report.incidents == 10
    assert report.notifications == 10
    assert report.suppressed == 0 and report.replay == 0
    assert report.dedupe_rate == 0.9
    assert report.p50_ms > 0 and report.p95_ms >= report.p50_ms
    assert report.p95_ms <= report.max_ms
    assert report.passed, report.failed_gates
    assert [gate.name for gate in report.gates] == [
        "dedupe_rate",
        "incident_count",
        "p95_ms",
    ]


def test_run_alert_load_fails_on_impossible_dedupe_threshold():
    report = run_alert_load(alerts=50, groups=5, min_dedupe=0.99)
    assert not report.passed
    assert "dedupe_rate" in report.failed_gates


def test_load_test_script_outputs_json_and_exit_code():
    completed = subprocess.run(
        [
            sys.executable,
            "scripts/load_test.py",
            "--alerts",
            "50",
            "--groups",
            "5",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-500:]
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["passed"] is True
    assert payload["alerts"] == 50
    assert payload["incidents"] == 5
    assert payload["dedupe_rate"] == 0.9
