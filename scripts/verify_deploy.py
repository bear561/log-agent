# -*- coding: utf-8 -*-
"""
@File    : scripts/verify_deploy.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P6 发布后校验脚本：检查健康探针、指标与版本，失败非零退出
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from logagent.ops.deploy_check import run_deploy_check  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="logagent deploy verification (/healthz /readyz /metrics)"
    )
    parser.add_argument(
        "--base-url",
        default="http://localhost:8000",
        help="服务基础地址",
    )
    parser.add_argument(
        "--expect-version",
        default=None,
        help="期望的根路径 version 字段",
    )
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--output", default=None)
    args = parser.parse_args(argv)

    report = run_deploy_check(
        args.base_url,
        expect_version=args.expect_version,
        timeout=args.timeout,
    )
    payload = report.model_dump(mode="json")
    payload["failed"] = report.failed
    if args.output:
        Path(args.output).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
