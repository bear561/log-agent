# -*- coding: utf-8 -*-
"""
@File    : scripts/restore_postgres.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P6 Postgres 恢复脚本：校验备份后执行 pg_restore，支持 --verify-only
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from logagent.ops.backup import BackupError, restore_database  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Postgres restore (pg_restore)")
    parser.add_argument(
        "--dsn",
        default=os.environ.get("LOGAGENT_DATABASE_URL"),
        help="Postgres DSN（默认 LOGAGENT_DATABASE_URL）",
    )
    parser.add_argument("--file", required=True, help="备份 .dump 文件")
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="仅校验备份文件，不执行恢复",
    )
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("--dsn or LOGAGENT_DATABASE_URL is required")
    try:
        result = restore_database(
            dsn=args.dsn,
            dump_path=args.file,
            verify_only=args.verify_only,
        )
    except BackupError as exc:
        print(f"restore failed: {exc}", file=sys.stderr)
        return 1
    print(result.model_dump_json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
