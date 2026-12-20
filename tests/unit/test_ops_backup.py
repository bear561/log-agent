# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_ops_backup.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P6 备份恢复测试：DSN 解析、密码脱敏、轮转、校验与恢复流程
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from logagent.ops.backup import (
    BackupError,
    backup_database,
    build_pg_env,
    parse_pg_dsn,
    prune_backups,
    restore_database,
    verify_backup_file,
)

ROOT = Path(__file__).resolve().parents[2]
DSN = "postgresql+psycopg://logagent:p%40ss@db.example:5433/logagent?sslmode=require"
SECRET = "p@ss"


class FakeRunner:
    def __init__(
        self,
        *,
        returncode: int = 0,
        stderr: str = "",
        write_bytes: bytes | None = b"PGDMPDATA",
        write_file: bool = True,
    ) -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.write_bytes = write_bytes
        self.write_file = write_file
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        if self.returncode == 0 and self.write_file and args[0] == "pg_dump":
            target = Path(args[args.index("--file") + 1])
            target.write_bytes(self.write_bytes or b"")
        return subprocess.CompletedProcess(
            args, self.returncode, "", self.stderr
        )


def test_parse_pg_dsn_and_env_redaction():
    parsed = parse_pg_dsn(DSN)
    assert parsed == {
        "PGHOST": "db.example",
        "PGPORT": "5433",
        "PGUSER": "logagent",
        "PGPASSWORD": SECRET,
        "PGDATABASE": "logagent",
        "PGSSLMODE": "require",
    }
    env = build_pg_env(
        "postgresql://u:pw@localhost/logs",
        base_env={"PATH": "/bin", "PGPASSWORD": "old"},
    )
    assert env["PGPASSWORD"] == "pw"
    assert env["PGHOST"] == "localhost"
    assert env["PGPORT"] == "5432"
    assert env["PATH"] == "/bin"
    for bad in ("", "sqlite:///x.db", "postgresql://:pw@/db"):
        with pytest.raises(BackupError):
            parse_pg_dsn(bad)


def test_backup_creates_checksum_prunes_and_hides_password(tmp_path):
    for name in (
        "logagent-20261201T021500Z.dump",
        "logagent-20261202T021500Z.dump",
    ):
        (tmp_path / name).write_bytes(b"old")
        (tmp_path / f"{name}.sha256").write_text("x  y\n", encoding="utf-8")
    runner = FakeRunner()
    result = backup_database(
        dsn=DSN,
        backup_dir=tmp_path,
        keep=2,
        now=datetime(2026, 12, 20, 2, 15, tzinfo=UTC),
        runner=runner,
    )
    target = tmp_path / "logagent-20261220T021500Z.dump"
    assert Path(result.path) == target
    assert result.database == "logagent"
    assert result.size_bytes == len(b"PGDMPDATA")
    assert result.sha256 == hashlib.sha256(b"PGDMPDATA").hexdigest()
    sidecar = tmp_path / "logagent-20261220T021500Z.dump.sha256"
    assert sidecar.read_text(encoding="utf-8").startswith(
        f"{result.sha256}  "
    )
    assert result.pruned == ["logagent-20261201T021500Z.dump"]
    assert not (tmp_path / "logagent-20261201T021500Z.dump").exists()
    assert not (tmp_path / "logagent-20261201T021500Z.dump.sha256").exists()
    assert (tmp_path / "logagent-20261202T021500Z.dump").exists()

    args, kwargs = runner.calls[0]
    assert args[0] == "pg_dump"
    assert "--format=custom" in args and "--no-owner" in args
    assert SECRET not in " ".join(args)
    assert kwargs["env"]["PGPASSWORD"] == SECRET
    assert kwargs["check"] is False


def test_backup_failure_errors_are_scrubbed_and_no_partial_file(
    tmp_path,
):
    runner = FakeRunner(returncode=1, stderr=f"auth failed for {SECRET}")
    with pytest.raises(BackupError) as exc:
        backup_database(
            dsn=DSN,
            backup_dir=tmp_path,
            now=datetime(2026, 12, 20, tzinfo=UTC),
            runner=runner,
        )
    message = str(exc.value)
    assert "pg_dump failed" in message
    assert SECRET not in message
    assert "***" in message
    assert list(tmp_path.glob("*.dump")) == []

    empty = FakeRunner(write_bytes=b"")
    with pytest.raises(BackupError, match="missing or empty"):
        backup_database(
            dsn=DSN,
            backup_dir=tmp_path,
            now=datetime(2026, 12, 20, tzinfo=UTC),
            runner=empty,
        )


def test_verify_backup_file_checks_size_and_sidecar(tmp_path):
    target = tmp_path / "logagent-x.dump"
    digest = hashlib.sha256(b"data").hexdigest()
    target.write_bytes(b"data")
    assert verify_backup_file(target) == digest  # 无边车允许通过
    sidecar = tmp_path / "logagent-x.dump.sha256"
    sidecar.write_text(f"{digest}  logagent-x.dump\n", encoding="utf-8")
    assert verify_backup_file(target) == digest
    sidecar.write_text("0" * 64 + "  logagent-x.dump\n", encoding="utf-8")
    with pytest.raises(BackupError, match="checksum"):
        verify_backup_file(target)
    empty = tmp_path / "empty.dump"
    empty.write_bytes(b"")
    with pytest.raises(BackupError, match="empty"):
        verify_backup_file(empty)
    with pytest.raises(BackupError, match="not found"):
        verify_backup_file(tmp_path / "missing.dump")


def test_restore_verify_only_and_execute(tmp_path):
    target = tmp_path / "logagent-x.dump"
    target.write_bytes(b"data")
    digest = hashlib.sha256(b"data").hexdigest()
    sidecar = tmp_path / "logagent-x.dump.sha256"
    sidecar.write_text(f"{digest}  logagent-x.dump\n", encoding="utf-8")

    runner = FakeRunner()
    verified = restore_database(
        dsn=DSN, dump_path=target, verify_only=True, runner=runner
    )
    assert verified.verified and not verified.restored
    assert runner.calls == []

    restored = restore_database(dsn=DSN, dump_path=target, runner=runner)
    assert restored.restored and restored.verified
    args, kwargs = runner.calls[0]
    assert args[0] == "pg_restore"
    assert {"--clean", "--if-exists", "--single-transaction"} <= set(args)
    assert "--dbname" in args
    assert args[args.index("--dbname") + 1] == "logagent"
    assert SECRET not in " ".join(args)
    assert kwargs["env"]["PGPASSWORD"] == SECRET

    failing = FakeRunner(returncode=1, stderr=f"cannot connect {SECRET}")
    with pytest.raises(BackupError) as exc:
        restore_database(dsn=DSN, dump_path=target, runner=failing)
    assert "pg_restore failed" in str(exc.value)
    assert SECRET not in str(exc.value)


def test_restore_refuses_corrupted_backup_without_running_runner(tmp_path):
    target = tmp_path / "bad.dump"
    target.write_bytes(b"data")
    (tmp_path / "bad.dump.sha256").write_text(
        f"{'0' * 64}  bad.dump\n", encoding="utf-8"
    )
    runner = FakeRunner()
    with pytest.raises(BackupError, match="checksum"):
        restore_database(dsn=DSN, dump_path=target, runner=runner)
    assert runner.calls == []


def test_prune_backups_keeps_at_least_one(tmp_path):
    for index in range(3):
        (tmp_path / f"logagent-2026120{index}T000000Z.dump").write_bytes(b"x")
    removed = prune_backups(tmp_path, keep=0)
    assert len(removed) == 2
    assert len(list(tmp_path.glob("logagent-*.dump"))) == 1


def test_backup_scripts_help_and_failure_exit(tmp_path):
    for script in ("scripts/backup_postgres.py", "scripts/restore_postgres.py"):
        help_run = subprocess.run(
            [sys.executable, script, "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert help_run.returncode == 0, help_run.stderr
    env = {
        **os.environ,
        "LOGAGENT_DATABASE_URL": DSN,
    }
    failed = subprocess.run(
        [
            sys.executable,
            "scripts/restore_postgres.py",
            "--file",
            str(tmp_path / "missing.dump"),
            "--verify-only",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode == 1
    assert "restore failed" in failed.stderr
    assert SECRET not in failed.stderr

    bash = shutil.which("bash")
    if bash is not None:
        syntax = subprocess.run(
            [bash, "-n", "scripts/configure_minio_versioning.sh"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert syntax.returncode == 0, syntax.stderr
    script_text = (ROOT / "scripts/configure_minio_versioning.sh").read_text(
        encoding="utf-8"
    )
    assert "set -euo pipefail" in script_text
    assert "mc version enable" in script_text
