# -*- coding: utf-8 -*-
"""
@File    : src/logagent/eval/load.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 告警入库回放：去重率与幂等正确性基线（SQLite 内存库，非并发性能数据）
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from logagent.config import Settings
from logagent.eval.models import GateResult
from logagent.incidents.ingest import AlertIngestService
from logagent.notifications.service import NotificationService
from logagent.storage.models import Base, Incident, NotificationDelivery

LOAD_NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


class LoadReport(BaseModel):
    alerts: int
    groups: int
    created: int = 0
    deduped: int = 0
    suppressed: int = 0
    replay: int = 0
    incidents: int = 0
    notifications: int = 0
    dedupe_rate: float = 0.0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    max_ms: float = 0.0
    gates: list[GateResult] = Field(default_factory=list)
    passed: bool = False
    duration_ms: float = 0.0

    @property
    def failed_gates(self) -> list[str]:
        """返回未通过的门禁名称列表。"""
        return [gate.name for gate in self.gates if not gate.passed]


def _percentile(values: list[float], percentile: float) -> float:
    """用最近秩法计算百分位数；空列表返回 0.0。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _default_scope() -> tuple[Any, Any]:
    """创建内存 SQLite 引擎与会话作用域，供负载测试默认使用。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    @contextmanager
    def scope():
        """内存库会话作用域：正常提交、异常回滚并关闭会话。"""
        session: Session = factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return scope, factory


def run_alert_load(
    *,
    alerts: int = 1000,
    groups: int = 50,
    tenant_id: str = "load",
    session_scope: Callable[[], Any] | None = None,
    now: datetime | None = None,
    min_dedupe: float = 0.9,
    max_p95_ms: float = 500.0,
) -> LoadReport:
    """在 SQLite 内存库回放告警入库服务并输出去重率与延迟分位。"""
    started = time.perf_counter()
    fixed_now = now or LOAD_NOW
    groups = max(1, min(groups, max(1, alerts)))
    settings = Settings().model_copy(
        update={
            "environment": "test",
            "notification_channels": ["log"],
            "alert_dedupe_window_minutes": 30,
            "alert_storm_threshold": max(100, alerts),
            "alert_rate_limit_per_minute": max(600, alerts),
            "alert_rate_limit_burst": max(100, alerts),
        }
    )
    service = AlertIngestService(
        settings,
        NotificationService(["log"], now=lambda: fixed_now),
        clock=lambda: fixed_now,
    )
    if session_scope is None:
        session_scope, _factory = _default_scope()
    durations: list[float] = []
    counts = {"created": 0, "deduped": 0, "suppressed": 0, "replay": 0}
    starts = (fixed_now - timedelta(minutes=10)).isoformat()
    with session_scope() as session:
        for index in range(alerts):
            group = index % groups
            payload = {
                "alerts": [
                    {
                        "status": "firing",
                        "labels": {
                            "alertname": f"HighErrorRate-{group}",
                            "service": f"svc-{group % 10}",
                            "severity": "warning",
                            "instance": f"node-{group}",
                        },
                        "annotations": {
                            "summary": "load test alert",
                        },
                        "startsAt": starts,
                    }
                ]
            }
            began = time.perf_counter()
            result = service.ingest(
                session,
                tenant_id=tenant_id,
                provider="alertmanager",
                payload=payload,
            )
            session.commit()
            durations.append((time.perf_counter() - began) * 1000.0)
            for outcome in result.results:
                counts[outcome.decision.value] += 1
        incidents = (
            session.query(Incident)
            .filter(Incident.tenant_id == tenant_id)
            .count()
        )
        notifications = (
            session.query(NotificationDelivery)
            .filter(NotificationDelivery.tenant_id == tenant_id)
            .count()
        )
    dedupe_rate = counts["deduped"] / alerts if alerts else 0.0
    p50 = _percentile(durations, 50)
    p95 = _percentile(durations, 95)
    gates = [
        GateResult(
            name="dedupe_rate",
            value=dedupe_rate,
            threshold=min_dedupe,
            passed=dedupe_rate >= min_dedupe,
        ),
        GateResult(
            name="incident_count",
            value=incidents,
            threshold=groups,
            passed=incidents <= groups,
        ),
        GateResult(
            name="p95_ms",
            value=p95,
            threshold=max_p95_ms,
            passed=p95 <= max_p95_ms,
        ),
    ]
    return LoadReport(
        alerts=alerts,
        groups=groups,
        created=counts["created"],
        deduped=counts["deduped"],
        suppressed=counts["suppressed"],
        replay=counts["replay"],
        incidents=incidents,
        notifications=notifications,
        dedupe_rate=dedupe_rate,
        p50_ms=p50,
        p95_ms=p95,
        max_ms=max(durations) if durations else 0.0,
        gates=gates,
        passed=all(gate.passed for gate in gates),
        duration_ms=(time.perf_counter() - started) * 1000.0,
    )


__all__ = ["LOAD_NOW", "LoadReport", "run_alert_load"]
