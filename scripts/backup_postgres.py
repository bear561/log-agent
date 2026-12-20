# -*- coding: utf-8 -*-
"""
@File    : scripts/backup_postgres.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P6 Postgres 备份脚本：pg_dump 自定义格式 + sha256 + 保留轮转
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from logagent.ops.backup import BackupError, backup_database  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Postgres backup (pg_dump)")
    parser.add_argument(
        "--dsn",
        default=os.environ.get("LOGAGENT_DATABASE_URL"),
        help="Postgres DSN（默认 LOGAGENT_DATABASE_URL）",
    )
    parser.add_argument(
        "--backup-dir",
        default=os.environ.get("LOGAGENT_BACKUP_DIR", "./backups"),
    )
    parser.add_argument("--keep", type=int, default=7)
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("--dsn or LOGAGENT_DATABASE_URL is required")
    try:
        result = backup_database(
            dsn=args.dsn,
            backup_dir=args.backup_dir,
            keep=args.keep,
        )
    except BackupError as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    print(result.model_dump_json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
