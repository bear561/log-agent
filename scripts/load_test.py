# -*- coding: utf-8 -*-
"""
@File    : scripts/load_test.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : P5 回放脚本：千级告警入库回放，输出去重率与延迟门禁（SQLite 内存库，非并发性能基线）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from logagent.eval.load import run_alert_load  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="logagent P5 alert load")
    parser.add_argument("--alerts", type=int, default=1000)
    parser.add_argument("--groups", type=int, default=50)
    parser.add_argument("--min-dedupe", type=float, default=0.9)
    parser.add_argument("--max-p95-ms", type=float, default=500.0)
    parser.add_argument("--output", default=None)
    args = parser.parse_args(argv)

    report = run_alert_load(
        alerts=args.alerts,
        groups=args.groups,
        min_dedupe=args.min_dedupe,
        max_p95_ms=args.max_p95_ms,
    )
    payload = report.model_dump(mode="json")
    if args.output:
        Path(args.output).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
