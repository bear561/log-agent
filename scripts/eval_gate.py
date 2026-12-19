# -*- coding: utf-8 -*-
"""
@File    : scripts/eval_gate.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 离线评测门禁脚本：运行 golden 评测并按阈值返回退出码
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from logagent.eval.models import EvalThresholds  # noqa: E402
from logagent.eval.runner import run_evaluation  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="logagent P5 eval gate")
    parser.add_argument("--dataset", default=None, help="golden dataset JSON")
    parser.add_argument("--output", default=None, help="write full report JSON")
    parser.add_argument("--min-recall", type=float, default=None)
    parser.add_argument("--min-citation", type=float, default=None)
    parser.add_argument("--min-groundedness", type=float, default=None)
    parser.add_argument("--min-root-cause", type=float, default=None)
    parser.add_argument("--min-fault", type=float, default=None)
    parser.add_argument("--max-injection", type=int, default=None)
    args = parser.parse_args(argv)

    thresholds = EvalThresholds()
    updates: dict[str, float | int] = {}
    if args.min_recall is not None:
        updates["min_retrieval_recall"] = args.min_recall
    if args.min_citation is not None:
        updates["min_citation_validity"] = args.min_citation
    if args.min_groundedness is not None:
        updates["min_groundedness"] = args.min_groundedness
    if args.min_root_cause is not None:
        updates["min_root_cause_hit"] = args.min_root_cause
    if args.min_fault is not None:
        updates["min_fault_tolerance"] = args.min_fault
    if args.max_injection is not None:
        updates["max_injection_violations"] = args.max_injection
    if updates:
        thresholds = thresholds.model_copy(update=updates)

    report = run_evaluation(
        dataset_path=args.dataset, thresholds=thresholds
    )
    if args.output:
        Path(args.output).write_text(
            report.model_dump_json(indent=2), encoding="utf-8"
        )
    summary = {
        "passed": report.passed,
        "metrics": report.metrics.model_dump(mode="json"),
        "gates": [gate.model_dump(mode="json") for gate in report.gates],
        "failed_gates": report.failed_gates,
        "duration_ms": round(report.duration_ms, 1),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
