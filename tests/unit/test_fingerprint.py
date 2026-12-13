# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_fingerprint.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警指纹测试：标签顺序无关、severity 忽略与维度隔离
"""

from datetime import UTC, datetime

from logagent.incidents.fingerprint import compute_fingerprint
from logagent.models.incident import AlertPayload


def _alert(**overrides):
    data = {
        "source": "alertmanager",
        "name": "HighErrorRate",
        "service": "payment-api",
        "severity": "critical",
        "labels": {
            "alertname": "HighErrorRate",
            "service": "payment-api",
            "instance": "a",
            "severity": "critical",
        },
        "starts_at": datetime(2026, 12, 13, 11, 0, tzinfo=UTC),
    }
    data.update(overrides)
    return AlertPayload(**data)


def test_fingerprint_is_label_order_independent_and_ignores_severity():
    a = _alert(
        labels={
            "alertname": "HighErrorRate",
            "service": "payment-api",
            "instance": "a",
            "severity": "critical",
        }
    )
    b = _alert(
        labels={
            "instance": "a",
            "severity": "warning",
            "service": "payment-api",
            "alertname": "HighErrorRate",
        }
    )
    assert compute_fingerprint("t1", a) == compute_fingerprint("t1", b)
    assert len(compute_fingerprint("t1", a)) == 40


def test_fingerprint_changes_with_tenant_service_name_or_label():
    base = compute_fingerprint("t1", _alert())
    assert compute_fingerprint("t2", _alert()) != base
    assert compute_fingerprint("t1", _alert(service="order-api")) != base
    assert compute_fingerprint("t1", _alert(name="Latency")) != base
    assert (
        compute_fingerprint(
            "t1",
            _alert(
                labels={
                    "alertname": "HighErrorRate",
                    "service": "payment-api",
                    "instance": "b",
                    "severity": "critical",
                }
            ),
        )
        != base
    )