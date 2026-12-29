# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_log_scanner.py
@Time    : 2026-12-24
@Author  : Xiong Jie
@Desc    : 定时日志异常扫描测试：规则加载、阈值命中、建单入队与活跃事故跳过
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from logagent.config import Settings
from logagent.scanners import (
    ScanRule,
    ScanRuleError,
    load_scan_rules,
    scan_anomalies,
)
from logagent.storage.models import Incident, LogSourceConfig, Service

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)


def _settings(**kwargs) -> Settings:
    base = {
        "environment": "test",
        "llm_api_key": "test-key",
        "llm_model": "test-model",
        "checkpointer": "memory",
        "scan_lookback_minutes": 5,
    }
    base.update(kwargs)
    return Settings(_env_file=None, **base)


def _seed_log(
    session_scope_factory,
    tmp_path,
    *,
    level: str = "ERROR",
    count: int = 2,
    service: str = "payment-api",
    source_name: str = "app-log",
) -> None:
    log_path = tmp_path / "app.log"
    lines = []
    for index in range(count):
        moment = (NOW - timedelta(minutes=index + 1)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        lines.append(f"{moment} {level} payment timeout calling bank\n")
    log_path.write_text("".join(lines), encoding="utf-8")
    with session_scope_factory() as session:
        session.add(
            Service(
                tenant_id="default",
                name=service,
                entry={
                    "service": service,
                    "repos": [],
                    "log_sources": [source_name],
                    "deploys": {},
                    "owners": [],
                },
            )
        )
        session.add(
            LogSourceConfig(
                tenant_id="default",
                name=source_name,
                kind="file",
                enabled=True,
                config={
                    "path": str(log_path),
                    "encoding": "utf-8",
                    "default_service": service,
                },
            )
        )


@pytest.mark.asyncio
async def test_scan_creates_incident_and_enqueues_jobs(
    session_scope_factory, tmp_path
) -> None:
    _seed_log(session_scope_factory, tmp_path)
    enqueued: list[tuple[str, tuple, str | None]] = []

    async def fake_enqueue(function, args, job_id):
        enqueued.append((function, args, job_id))

    settings = _settings()
    rule = ScanRule(name="error_logs", threshold=2, severity="warning")
    report = await scan_anomalies(
        settings,
        now=NOW,
        rules=[rule],
        enqueue=fake_enqueue,
        session_scope=session_scope_factory,
    )

    assert report.scanned_tenants == 1
    assert report.scanned_services == 1
    assert report.errors == []
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.service == "payment-api"
    assert finding.rule == "error_logs"
    assert finding.matched >= 2
    assert finding.decision == "created"
    assert finding.sources == ["app-log"]
    assert {name for name, _, _ in enqueued} == {
        "deliver_notification",
        "analyze_incident",
    }
    analyze = next(item for item in enqueued if item[0] == "analyze_incident")
    assert analyze[1] == ("default", finding.incident_id)
    assert analyze[2] == f"analyze:{finding.incident_id}"

    with session_scope_factory() as session:
        incidents = session.query(Incident).all()
        assert len(incidents) == 1
        assert incidents[0].id == finding.incident_id
        assert incidents[0].source == "scanner"
        assert incidents[0].labels["rule"] == "error_logs"

    # 同一异常仍有未关闭事故时，再次扫描跳过，不重复建单/入队
    again = await scan_anomalies(
        settings,
        now=NOW + timedelta(minutes=1),
        rules=[rule],
        enqueue=fake_enqueue,
        session_scope=session_scope_factory,
    )
    assert again.findings == []
    assert again.skipped_active == 1
    assert len(enqueued) == 2


@pytest.mark.asyncio
async def test_scan_alert_annotations_include_stack_summary(
    session_scope_factory, tmp_path
) -> None:
    log_path = tmp_path / "stack.log"
    framework = "\n".join(
        f"\tat org.springframework.data.redis.Frame{index}.call(Frame.java:{index})"
        for index in range(20)
    )
    log_path.write_text(
        "2026-12-24 09:59:00 ERROR request failed\n"
        "org.springframework.data.redis.RedisSystemException: Error in execution\n"
        f"{framework}\n"
        "\tat com.zhiwei.service.impl.VoucherOrderServiceImpl."
        "seckillVoucher(VoucherOrderServiceImpl.java:285)\n"
        "\tat com.zhiwei.agent.controller.AgentOrderController."
        "confirm(AgentOrderController.java:49)\n"
        "Caused by: io.lettuce.core.RedisCommandExecutionException: "
        "ERR user_script:19: attempt to compare nil with number\n",
        encoding="utf-8",
    )
    with session_scope_factory() as session:
        session.add(
            Service(
                tenant_id="default",
                name="my-local-app",
                entry={
                    "service": "my-local-app",
                    "repos": [],
                    "log_sources": ["stack-log"],
                    "deploys": {},
                    "owners": [],
                },
            )
        )
        session.add(
            LogSourceConfig(
                tenant_id="default",
                name="stack-log",
                kind="file",
                enabled=True,
                config={
                    "path": str(log_path),
                    "encoding": "utf-8",
                    "default_service": "my-local-app",
                },
            )
        )

    report = await scan_anomalies(
        _settings(),
        now=NOW,
        rules=[ScanRule(name="errors")],
        session_scope=session_scope_factory,
    )
    assert len(report.findings) == 1
    with session_scope_factory() as session:
        incident = session.get(Incident, report.findings[0].incident_id)
        assert incident is not None
        annotations = incident.annotations or {}
        assert "exception" in annotations
        assert "RedisSystemException" in annotations["exception"]
        assert "VoucherOrderServiceImpl.seckillVoucher" in annotations["stack_trace"]
        assert "AgentOrderController.confirm" in annotations["stack_trace"]
        assert "ERR user_script:19" in annotations["stack_trace"]


@pytest.mark.asyncio
async def test_scan_does_not_skip_when_active_incident_is_stale(
    session_scope_factory, tmp_path
) -> None:
    _seed_log(session_scope_factory, tmp_path)
    settings = _settings(alert_dedupe_window_minutes=30)
    rule = ScanRule(name="errors", threshold=1)

    first = await scan_anomalies(
        settings,
        now=NOW,
        rules=[rule],
        session_scope=session_scope_factory,
    )
    assert len(first.findings) == 1
    with session_scope_factory() as session:
        incident = session.get(Incident, first.findings[0].incident_id)
        assert incident is not None
        incident.last_seen_at = NOW - timedelta(hours=2)

    second = await scan_anomalies(
        settings,
        now=NOW + timedelta(minutes=1),
        rules=[rule],
        session_scope=session_scope_factory,
    )
    assert second.skipped_active == 0
    assert len(second.findings) == 1
    assert second.findings[0].incident_id != first.findings[0].incident_id


@pytest.mark.asyncio
async def test_scan_respects_threshold_and_levels(
    session_scope_factory, tmp_path
) -> None:
    _seed_log(session_scope_factory, tmp_path, level="INFO", count=3)
    settings = _settings()

    report = await scan_anomalies(
        settings,
        now=NOW,
        rules=[ScanRule(name="errors", levels=["error"], threshold=1)],
        session_scope=session_scope_factory,
    )
    assert report.findings == []
    assert report.skipped_active == 0

    with session_scope_factory() as session:
        assert session.query(Incident).count() == 0


@pytest.mark.asyncio
async def test_scan_without_llm_skips_analysis_enqueue(
    session_scope_factory, tmp_path
) -> None:
    _seed_log(session_scope_factory, tmp_path, count=1)
    enqueued: list[tuple[str, tuple, str | None]] = []

    async def fake_enqueue(function, args, job_id):
        enqueued.append((function, args, job_id))

    report = await scan_anomalies(
        _settings(llm_api_key=None, llm_model=None),
        now=NOW,
        rules=[ScanRule(name="errors")],
        enqueue=fake_enqueue,
        session_scope=session_scope_factory,
    )
    assert len(report.findings) == 1
    assert [name for name, _, _ in enqueued] == ["deliver_notification"]


def test_load_scan_rules_default_and_yaml(tmp_path) -> None:
    default_rules = load_scan_rules(None)
    assert default_rules[0].name == "error_logs"
    assert "error" in default_rules[0].levels

    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(
        "rules:\n"
        "  - name: frontend_errors\n"
        "    services: [frontend]\n"
        "    log_sources: [frontend-err]\n"
        "    levels: [ERROR, warn]\n"
        "    keywords: [upstream]\n"
        "    threshold: 3\n"
        "    window_minutes: 10\n"
        "    severity: HIGH\n",
        encoding="utf-8",
    )
    loaded = load_scan_rules(rules_path)
    assert len(loaded) == 1
    rule = loaded[0]
    assert rule.name == "frontend_errors"
    assert rule.services == ["frontend"]
    assert rule.log_sources == ["frontend-err"]
    assert rule.levels == ["error", "warn"]
    assert rule.threshold == 3
    assert rule.window_minutes == 10
    assert rule.severity == "high"

    with pytest.raises(ScanRuleError):
        load_scan_rules(tmp_path / "missing.yaml")

    bad_path = tmp_path / "bad.yaml"
    bad_path.write_text("- name: Bad Name\n  threshold: 1\n", encoding="utf-8")
    with pytest.raises(ScanRuleError):
        load_scan_rules(bad_path)
