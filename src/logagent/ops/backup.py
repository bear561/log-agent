# -*- coding: utf-8 -*-
"""
@File    : src/logagent/ops/backup.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : Postgres 备份/恢复：pg_dump/pg_restore 封装、sha256 校验、轮转与密码脱敏
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import BaseModel, Field

Runner = Callable[..., subprocess.CompletedProcess[str]]


class BackupError(RuntimeError):
    """备份/恢复失败（消息中不得出现数据库密码）。"""


class BackupResult(BaseModel):
    database: str
    path: str
    size_bytes: int
    sha256: str
    pruned: list[str] = Field(default_factory=list)
    duration_ms: float = 0.0


class RestoreResult(BaseModel):
    database: str
    path: str
    sha256: str
    verified: bool = True
    restored: bool = False


def parse_pg_dsn(dsn: str) -> dict[str, str]:
    """把 SQLAlchemy/psycopg DSN 解析为 PG* 环境变量，密码不进 argv。"""
    if not isinstance(dsn, str) or not dsn.strip():
        raise BackupError("database dsn is empty")
    parts = urlsplit(dsn.strip())
    if not parts.scheme.startswith("postgresql"):
        raise BackupError("unsupported database dsn scheme")
    host = parts.hostname
    if not host:
        raise BackupError("database dsn missing host")
    env: dict[str, str] = {
        "PGHOST": host,
        "PGPORT": str(parts.port or 5432),
    }
    if parts.username:
        env["PGUSER"] = unquote(parts.username)
    if parts.password:
        env["PGPASSWORD"] = unquote(parts.password)
    database = unquote(parts.path.lstrip("/"))
    if database:
        env["PGDATABASE"] = database
    query = parse_qs(parts.query)
    ssl_values = query.get("sslmode")
    sslmode = ssl_values[0] if ssl_values else None
    if sslmode:
        env["PGSSLMODE"] = sslmode
    return env


def build_pg_env(
    dsn: str, base_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """基于进程环境构造 PG* 环境变量，清除外部 PGPASSWORD 后写入 DSN 参数。"""
    env = dict(os.environ if base_env is None else base_env)
    env.pop("PGPASSWORD", None)
    env.update(parse_pg_dsn(dsn))
    return env


def _scrub(text: str, env: Mapping[str, str]) -> str:
    """把错误输出中的数据库密码替换为 ***。"""
    password = env.get("PGPASSWORD")
    if password:
        text = text.replace(password, "***")
    return text


def _run(
    args: Sequence[str], *, env: dict[str, str], runner: Runner
) -> subprocess.CompletedProcess[str]:
    """以给定环境运行外部命令；启动失败转为 BackupError。"""
    try:
        return runner(
            list(args),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        raise BackupError(
            f"command failed to start: {type(exc).__name__}"
        ) from None


def _sha256_file(path: Path) -> str:
    """流式计算文件 SHA-256 十六进制摘要。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prune_backups(backup_dir: Path, keep: int) -> list[str]:
    """只保留最新 keep 份备份及其 .sha256 校验文件，返回被删除文件名。"""
    keep_count = max(1, int(keep))
    dumps = sorted(
        backup_dir.glob("logagent-*.dump"), key=lambda item: item.name
    )
    if len(dumps) <= keep_count:
        return []
    removed: list[str] = []
    for old in dumps[: len(dumps) - keep_count]:
        old.unlink(missing_ok=True)
        old.with_name(f"{old.name}.sha256").unlink(missing_ok=True)
        removed.append(old.name)
    return removed


def verify_backup_file(path: str | Path) -> str:
    """校验备份文件存在、非空且与旁路 .sha256 一致，返回 SHA-256。"""
    target = Path(path)
    if not target.is_file():
        raise BackupError(f"backup file not found: {target.name}")
    if target.stat().st_size <= 0:
        raise BackupError(f"backup file is empty: {target.name}")
    digest = _sha256_file(target)
    sidecar = target.with_name(f"{target.name}.sha256")
    if sidecar.is_file():
        expected = (
            sidecar.read_text(encoding="utf-8").strip().split()
        )
        if not expected or expected[0].lower() != digest:
            raise BackupError(f"backup checksum mismatch: {target.name}")
    return digest


def backup_database(
    *,
    dsn: str,
    backup_dir: str | Path,
    keep: int = 7,
    now: datetime | None = None,
    runner: Runner | None = None,
) -> BackupResult:
    """用 pg_dump 生成 custom 格式备份，写入校验文件并按保留数轮转。"""
    env = build_pg_env(dsn)
    directory = Path(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    target = directory / f"logagent-{stamp}.dump"
    started = time.perf_counter()
    result = _run(
        [
            "pg_dump",
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            "--file",
            str(target),
        ],
        env=env,
        runner=runner or subprocess.run,
    )
    if result.returncode != 0:
        target.unlink(missing_ok=True)
        message = _scrub((result.stderr or "")[:500], env)
        raise BackupError(
            f"pg_dump failed ({result.returncode}): {message}"
        )
    if not target.is_file() or target.stat().st_size <= 0:
        target.unlink(missing_ok=True)
        raise BackupError("pg_dump produced missing or empty backup")
    digest = _sha256_file(target)
    target.with_name(f"{target.name}.sha256").write_text(
        f"{digest}  {target.name}\n", encoding="utf-8"
    )
    pruned = prune_backups(directory, keep)
    return BackupResult(
        database=env.get("PGDATABASE", ""),
        path=str(target),
        size_bytes=target.stat().st_size,
        sha256=digest,
        pruned=pruned,
        duration_ms=(time.perf_counter() - started) * 1000.0,
    )


def restore_database(
    *,
    dsn: str,
    dump_path: str | Path,
    verify_only: bool = False,
    runner: Runner | None = None,
) -> RestoreResult:
    """先校验备份文件完整性；verify_only 为真只校验，否则用 pg_restore 恢复。"""
    env = build_pg_env(dsn)
    target = Path(dump_path)
    digest = verify_backup_file(target)
    if verify_only:
        return RestoreResult(
            database=env.get("PGDATABASE", ""),
            path=str(target),
            sha256=digest,
            verified=True,
            restored=False,
        )
    database = env.get("PGDATABASE")
    if not database:
        raise BackupError("database dsn missing database name")
    result = _run(
        [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-privileges",
            "--single-transaction",
            "--dbname",
            database,
            str(target),
        ],
        env=env,
        runner=runner or subprocess.run,
    )
    if result.returncode != 0:
        message = _scrub((result.stderr or "")[:500], env)
        raise BackupError(
            f"pg_restore failed ({result.returncode}): {message}"
        )
    return RestoreResult(
        database=env.get("PGDATABASE", ""),
        path=str(target),
        sha256=digest,
        verified=True,
        restored=True,
    )


__all__ = [
    "BackupError",
    "BackupResult",
    "RestoreResult",
    "build_pg_env",
    "backup_database",
    "parse_pg_dsn",
    "prune_backups",
    "restore_database",
    "verify_backup_file",
]
