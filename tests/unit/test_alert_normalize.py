# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_alert_normalize.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警归一化测试：多平台映射、脱敏、截断与非法负载
"""

from datetime import UTC, datetime

import pytest

from logagent.incidents.normalize import (
    AlertNormalizationError,
    UnsupportedProvider,
    normalize_alerts,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def test_alertmanager_group_maps_each_alert():
    payload = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "fingerprint": "am-1",
                "labels": {
                    "alertname": "HighErrorRate",
                    "severity": "critical",
                    "service": "payment-api",
                    "instance": "10.0.0.1:8080",
                },
                "annotations": {"summary": "错误率升高"},
                "startsAt": "2026-12-13T11:50:00Z",
            },
            {
                "status": "resolved",
                "labels": {
                    "alertname": "Latency",
                    "service": "order-api",
                    "severity": "warning",
                },
                "annotations": {},
                "startsAt": "2026-12-13T11:00:00Z",
            },
        ],
    }
    alerts = normalize_alerts("alertmanager", payload, now=NOW)
    assert len(alerts) == 2
    assert alerts[0].name == "HighErrorRate"
    assert alerts[0].service == "payment-api"
    assert alerts[0].severity == "critical"
    assert alerts[0].event_key == "am-1"
    assert alerts[0].starts_at == datetime(2026, 12, 13, 11, 50, tzinfo=UTC)
    assert alerts[1].status == "resolved"
    assert alerts[1].event_key is None


def test_grafana_and_generic_single_alert():
    grafana = {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "DiskFull",
                    "service": "db",
                    "severity": "high",
                },
                "annotations": {},
                "startsAt": "2026-12-13T11:00:00Z",
            }
        ],
    }
    generic = {
        "name": "QueueBacklog",
        "service": "worker",
        "severity": "warning",
        "starts_at": "2026-12-13T10:00:00Z",
        "labels": {"queue": "mail"},
        "annotations": {"runbook": "https://x"},
    }
    assert normalize_alerts("grafana", grafana, now=NOW)[0].name == "DiskFull"
    alert = normalize_alerts("generic", generic, now=NOW)[0]
    assert alert.name == "QueueBacklog"
    assert alert.labels["queue"] == "mail"
    assert alert.service == "worker"


def test_missing_start_time_uses_injected_now():
    alert = normalize_alerts(
        "generic", {"name": "X", "labels": {}, "annotations": {}}, now=NOW
    )[0]
    assert alert.starts_at == NOW


def test_values_are_redacted_and_truncated():
    alert = normalize_alerts(
        "generic",
        {
            "name": "Leak",
            "labels": {"email": "a@b.com", "long": "x" * 5000},
            "annotations": {"phone": "13800138000", "long": "y" * 9000},
        },
        now=NOW,
    )[0]
    assert "[REDACTED:email]" in alert.labels["email"]
    assert "[REDACTED:phone]" in alert.annotations["phone"]
    assert len(alert.labels["long"]) == 2048
    assert len(alert.annotations["long"]) == 8192
    assert "[REDACTED:phone]" in alert.raw["annotations"]["phone"]


def test_invalid_payloads_raise_before_any_result():
    with pytest.raises(UnsupportedProvider):
        normalize_alerts("pagerduty", {"alerts": [{}]}, now=NOW)
    with pytest.raises(AlertNormalizationError):
        normalize_alerts("alertmanager", {"alerts": []}, now=NOW)
    with pytest.raises(AlertNormalizationError):
        normalize_alerts(
            "alertmanager",
            {"alerts": [{"labels": {"alertname": "x"}}] * 101},
            now=NOW,
            max_alerts=100,
        )