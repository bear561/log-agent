# -*- coding: utf-8 -*-
"""
@File    : scripts/smoke_p2.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : P2 端到端冒烟：真实 Postgres，验证去重、风暴、通知投递与审计（依赖 Docker）
"""

from __future__ import annotations

import asyncio
from typing import Any

from logagent.config import get_settings
from logagent.incidents.ingest import AlertIngestService
from logagent.models.alert import AlertDecision
from logagent.notifications.base import NotificationChannel, NotificationMessage
from logagent.notifications.registry import NotificationRegistry
from logagent.notifications.service import (
    NotificationService,
    deliver_delivery,
    list_due_delivery_ids,
)
from logagent.storage.db import session_scope
from logagent.storage.models import (
    AlertEvent,
    AuditLog,
    Incident,
    NotificationDelivery,
)
from logagent.utils.time import utcnow

TENANT = "smoke-p2"


class FakeChannel(NotificationChannel):
    name = "smoke"

    def __init__(self) -> None:
        self.sent: list[NotificationMessage] = []

    async def send(self, message: NotificationMessage) -> None:
        self.sent.append(message)

    async def aclose(self) -> None:
        return None


def _alert(name: str) -> dict[str, Any]:
    return {
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": name,
                    "service": "payment-api",
                    "severity": "critical",
                },
                "annotations": {"summary": "smoke"},
                "startsAt": "2026-12-13T11:50:00Z",
            }
        ]
    }


def _cleanup() -> None:
    with session_scope() as session:
        for model in (
            NotificationDelivery,
            AlertEvent,
            AuditLog,
            Incident,
        ):
            session.query(model).filter(
                model.tenant_id == TENANT
            ).delete(synchronize_session=False)


async def main() -> None:
    _cleanup()
    base = get_settings()
    settings = base.model_copy(
        update={
            "notification_channels": ["smoke"],
            "alert_storm_threshold": 3,
            "alert_dedupe_window_minutes": 30,
        }
    )
    service = AlertIngestService(
        settings, NotificationService(settings.notification_channels)
    )

    with session_scope() as session:
        decisions = []
        for index in range(3):
            result = service.ingest(
                session,
                tenant_id=TENANT,
                provider="alertmanager",
                payload=_alert("SmokeDedupe"),
                idempotency_key=f"dedupe-{index}",
            )
            decisions.append(result.results[0].decision)
        incident = (
            session.query(Incident)
            .filter(Incident.tenant_id == TENANT)
            .one()
        )
        print("dedupe decisions:", [item.value for item in decisions])
        print("occurrence_count:", incident.occurrence_count)
        assert decisions == [
            AlertDecision.CREATED,
            AlertDecision.DEDUPED,
            AlertDecision.DEDUPED,
        ]
        assert incident.occurrence_count == 3

    storm_settings = settings.model_copy(
        update={"alert_storm_threshold": 2}
    )
    storm_service = AlertIngestService(
        storm_settings, NotificationService(storm_settings.notification_channels)
    )
    with session_scope() as session:
        storm_decisions = []
        for index in range(3):
            result = storm_service.ingest(
                session,
                tenant_id=TENANT,
                provider="alertmanager",
                payload=_alert("SmokeStorm"),
                idempotency_key=f"storm-{index}",
            )
            storm_decisions.append(result.results[0].decision)
        events = {
            row.event
            for row in session.query(NotificationDelivery).filter(
                NotificationDelivery.tenant_id == TENANT
            )
        }
        print("storm decisions:", [item.value for item in storm_decisions])
        print("notification events:", sorted(events))
        assert storm_decisions == [
            AlertDecision.CREATED,
            AlertDecision.DEDUPED,
            AlertDecision.SUPPRESSED,
        ]
        assert events == {"incident_created", "storm_detected"}

    channel = FakeChannel()
    registry = NotificationRegistry([channel])
    with session_scope() as session:
        delivery_ids = list_due_delivery_ids(session, now=utcnow())
    assert delivery_ids
    for delivery_id in delivery_ids:
        status = await deliver_delivery(
            delivery_id, registry=registry, max_attempts=3
        )
        assert status == "sent", status
    print("notifications sent:", len(channel.sent))

    with session_scope() as session:
        actions = {
            row.action
            for row in session.query(AuditLog).filter(
                AuditLog.tenant_id == TENANT
            )
        }
    print("audit actions:", sorted(actions))
    assert {
        "alert.received",
        "incident.created",
        "alert.deduped",
        "alert.suppressed",
    } <= actions
    print("P2 smoke OK")


if __name__ == "__main__":
    asyncio.run(main())