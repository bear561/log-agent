# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_p6_runtime.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P6 运行时测试：优雅退出配置、JSON 日志、Worker 属性与发布后校验
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import httpx
import respx
from typer.testing import CliRunner

import logagent.cli as cli_module
from logagent.cli import app
from logagent.config import Settings, get_settings
from logagent.observability.logging import configure_logging
from logagent.ops.deploy_check import run_deploy_check
from logagent.worker.main import WorkerSettings

ROOT = Path(__file__).resolve().parents[2]


def test_p6_settings_defaults(monkeypatch):
    for key in (
        "API_GRACEFUL_SHUTDOWN_SECONDS",
        "LOG_JSON",
        "WORKER_MAX_JOBS",
        "WORKER_JOB_COMPLETION_WAIT_SECONDS",
    ):
        monkeypatch.delenv(f"LOGAGENT_{key}", raising=False)
    settings = Settings(_env_file=None)
    assert settings.api_graceful_shutdown_seconds == 30
    assert settings.log_json is False
    assert settings.worker_max_jobs == 10
    assert settings.worker_job_completion_wait_seconds == 30


def test_configure_logging_json_and_console_renderers():
    import structlog

    configure_logging("INFO", json_output=True)
    processors = structlog.get_config()["processors"]
    assert isinstance(processors[-1], structlog.processors.JSONRenderer)
    configure_logging("INFO", json_output=False)
    processors = structlog.get_config()["processors"]
    assert isinstance(processors[-1], structlog.dev.ConsoleRenderer)


def test_worker_settings_graceful_attributes_and_hooks():
    settings = get_settings()
    assert WorkerSettings.max_jobs == settings.worker_max_jobs
    assert (
        WorkerSettings.job_completion_wait
        == settings.worker_job_completion_wait_seconds
    )
    assert callable(WorkerSettings.on_startup)
    assert callable(WorkerSettings.on_shutdown)
    asyncio.run(WorkerSettings.on_startup({}))
    asyncio.run(WorkerSettings.on_shutdown({}))


def test_serve_passes_graceful_shutdown_to_uvicorn(monkeypatch):
    captured: dict = {}

    def fake_run(app_path, **kwargs):
        captured["app"] = app_path
        captured.update(kwargs)

    monkeypatch.setattr(cli_module.uvicorn, "run", fake_run)
    result = CliRunner().invoke(app, ["serve", "--host", "127.0.0.1", "--port", "9001"])
    assert result.exit_code == 0, result.output
    assert captured["app"] == "logagent.api.app:app"
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 9001
    assert captured["timeout_graceful_shutdown"] == (
        get_settings().api_graceful_shutdown_seconds
    )


def test_deploy_check_passes_for_healthy_service():
    with respx.mock(assert_all_called=True) as mock:
        mock.get("http://api.local/healthz").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        mock.get("http://api.local/readyz").mock(
            return_value=httpx.Response(200, json={"status": "ready"})
        )
        mock.get("http://api.local/metrics").mock(
            return_value=httpx.Response(
                200, text="# HELP logagent_http_requests_total x\n"
            )
        )
        mock.get("http://api.local/").mock(
            return_value=httpx.Response(200, json={"version": "0.1.0"})
        )
        report = run_deploy_check("http://api.local/", expect_version="0.1.0")
    assert report.passed
    assert not report.failed
    assert [item.name for item in report.checks] == [
        "/healthz",
        "/readyz",
        "/metrics",
        "version",
    ]


def test_deploy_check_reports_not_ready_and_version_mismatch():
    with respx.mock(assert_all_called=True) as mock:
        mock.get("http://api.local/healthz").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        mock.get("http://api.local/readyz").mock(
            return_value=httpx.Response(503, json={"detail": "db down"})
        )
        mock.get("http://api.local/metrics").mock(
            return_value=httpx.Response(200, text="logagent_http_requests_total")
        )
        mock.get("http://api.local/").mock(
            return_value=httpx.Response(200, json={"version": "0.0.9"})
        )
        report = run_deploy_check("http://api.local", expect_version="0.1.0")
    assert not report.passed
    assert set(report.failed) == {"/readyz", "version"}

    with respx.mock:
        respx.get("http://down.local/healthz").mock(
            side_effect=httpx.ConnectError("refused")
        )
        respx.get("http://down.local/readyz").mock(
            side_effect=httpx.ConnectError("refused")
        )
        respx.get("http://down.local/metrics").mock(
            side_effect=httpx.ConnectError("refused")
        )
        down = run_deploy_check("http://down.local")
    assert not down.passed
    assert set(down.failed) == {"/healthz", "/readyz", "/metrics"}


def test_verify_deploy_script_help_and_failure_exit_code():
    help_run = subprocess.run(
        [sys.executable, "scripts/verify_deploy.py", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_run.returncode == 0
    assert "--base-url" in help_run.stdout

    failed = subprocess.run(
        [
            sys.executable,
            "scripts/verify_deploy.py",
            "--base-url",
            "http://127.0.0.1:9",
            "--timeout",
            "0.2",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode == 1
    assert '"passed": false' in failed.stdout
