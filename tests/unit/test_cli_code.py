# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_cli_code.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : P3a CLI 测试：catalog sync、index-repo 与 resolve-stack 降级输出
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import yaml
from typer.testing import CliRunner

import logagent.cli as cli_module
from logagent.cli import app
from logagent.config import Settings
from logagent.repos.services import CodeServices
from logagent.storage.models import Repo, RepoCommit, Service

runner = CliRunner()


def _scope(session_factory):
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


def test_catalog_sync_command(monkeypatch, tmp_path, session_factory):
    tenant_dir = tmp_path / "catalog" / "t1"
    tenant_dir.mkdir(parents=True)
    (tenant_dir / "payment.yaml").write_text(
        yaml.safe_dump(
            {
                "service": "payment-api",
                "repos": [],
                "deploys": {"prod": {"commit": "abc1234"}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli_module, "session_scope", _scope(session_factory))
    result = runner.invoke(
        app,
        [
            "catalog",
            "sync",
            "--tenant",
            "t1",
            "--catalog-dir",
            str(tmp_path / "catalog"),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "created=1" in result.output
    with session_factory() as session:
        assert (
            session.query(Service).filter_by(tenant_id="t1").count() == 1
        )


def test_catalog_sync_invalid_reports_and_exits_nonzero(
    monkeypatch, tmp_path, session_factory
):
    tenant_dir = tmp_path / "catalog" / "t1"
    tenant_dir.mkdir(parents=True)
    (tenant_dir / "bad.yaml").write_text(
        "service: [oops", encoding="utf-8"
    )
    monkeypatch.setattr(cli_module, "session_scope", _scope(session_factory))
    result = runner.invoke(
        app,
        [
            "catalog",
            "sync",
            "--tenant",
            "t1",
            "--catalog-dir",
            str(tmp_path / "catalog"),
        ],
    )
    assert result.exit_code == 1
    assert "bad.yaml" in result.output


def test_resolve_stack_command_degrades_without_catalog(
    monkeypatch, tmp_path, session_factory
):
    stack = tmp_path / "stack.txt"
    stack.write_text("at com.acme.A.b(A.java:1)\n", encoding="utf-8")

    def fake_build_services(settings, **kwargs):
        return CodeServices(
            settings=settings,
            session_scope=_scope(session_factory),
        )

    monkeypatch.setattr(
        cli_module, "build_code_services", fake_build_services
    )
    result = runner.invoke(
        app,
        [
            "resolve-stack",
            str(stack),
            "payment-api",
            "--tenant",
            "t1",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["degraded"] is True
    assert payload["reason"] == "no_deploy_commit"


def test_index_repo_command(
    monkeypatch, tmp_path, git_repo_factory, session_factory
):
    repo_dir, shas = git_repo_factory(
        [{"app.py": "def f():\n    return 1\n"}]
    )
    settings = Settings(
        _env_file=None,
        repo_cache_dir=str(tmp_path / "cache"),
        git_timeout_seconds=20,
    )
    monkeypatch.setattr(cli_module, "get_settings", lambda: settings)
    monkeypatch.setattr(cli_module, "session_scope", _scope(session_factory))
    with session_factory() as session:
        session.add(
            Repo(
                tenant_id="t1",
                name="acme/demo",
                provider="generic",
                url=repo_dir.as_uri(),
            )
        )
        session.commit()
    result = runner.invoke(
        app,
        ["index-repo", "acme/demo", shas[0], "--tenant", "t1"],
    )
    assert result.exit_code == 0, result.output
    assert "status=ready" in result.output
    with session_factory() as session:
        row = session.query(RepoCommit).one()
        assert row.commit == shas[0]
        assert row.symbol_count >= 1
    missing = runner.invoke(
        app,
        ["index-repo", "no/such", shas[0], "--tenant", "t1"],
    )
    assert missing.exit_code == 1
