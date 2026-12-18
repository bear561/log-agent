# -*- coding: utf-8 -*-
"""
@File    : tests/conftest.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : pytest 全局配置：测试环境变量与 SQLite 会话夹具
"""

import os
import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from logagent.storage.models import Base

os.environ.setdefault("LOGAGENT_ENVIRONMENT", "test")
os.environ.setdefault("LOGAGENT_OTEL_ENABLED", "false")


@pytest.fixture
def sqlite_engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def session_factory(sqlite_engine):
    return sessionmaker(bind=sqlite_engine, expire_on_commit=False, autoflush=False)


@pytest.fixture
def session_scope_factory(session_factory):
    @contextmanager
    def scope():
        session = session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return scope


@pytest.fixture
def git_repo_factory(tmp_path):
    """构造本地临时 git 仓库：commits 为 [{path: content}]，content=None 表示删除。"""

    def make(
        commits: list[dict[str, str | None]], subdir: str = "src"
    ) -> tuple[Path, list[str]]:
        repo_dir = tmp_path / subdir / "repo"
        repo_dir.mkdir(parents=True)
        base_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

        def git(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", *args],
                cwd=repo_dir,
                env=env or base_env,
                check=True,
                capture_output=True,
                text=True,
            )

        git("init", "-q", "-b", "main")
        git("config", "user.email", "dev@example.com")
        git("config", "user.name", "Dev")
        git("config", "commit.gpgsign", "false")

        shas: list[str] = []
        for index, files in enumerate(commits):
            for path, content in files.items():
                target = repo_dir / path
                if content is None:
                    if target.exists():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
            git("add", "-A")
            stamp = (datetime(2026, 12, 1, 10, tzinfo=UTC) + timedelta(days=index)).isoformat()
            commit_env = {
                **base_env,
                "GIT_AUTHOR_DATE": stamp,
                "GIT_COMMITTER_DATE": stamp,
            }
            git("commit", "-q", "-m", f"commit {index}", env=commit_env)
            shas.append(git("rev-parse", "HEAD").stdout.strip())
        return repo_dir, shas

    return make