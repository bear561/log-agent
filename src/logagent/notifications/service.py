# -*- coding: utf-8 -*-
"""
@File    : src/logagent/notifications/service.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 通知投递服务：幂等落库、按渠道发送、退避重试与死信
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from logagent.notifications.base import NotificationMessage
from logagent.notifications.registry import NotificationRegistry
from logagent.observability.audit import record_audit
from logagent.observability.metrics import NOTIFICATION_DELIVERIES
from logagent.storage.db import session_scope
from logagent.storage.models import Incident, NotificationDelivery
from logagent.utils.time import utcnow

SessionScope = Callable[[], AbstractContextManager[Session]]


class NotificationService:
    """把事故事件落成各渠道的待投递记录。"""

    def __init__(
        self,
        channels: list[str],
        *,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._channels = list(channels)
        self._now = now

    def create_for_incident(
        self,
        db: Session,
        incident: Incident,
        *,
        event: str,
        text: str | None = None,
    ) -> list[str]:
        """为事故事件按渠道幂等创建待投递记录，返回各投递 ID（含已存在的）。"""
        message = NotificationMessage(
            event=event,
            tenant_id=incident.tenant_id,
            incident_id=incident.id,
            title=incident.title,
            text=text
            or (
                f"[{incident.severity}] {incident.title}"
                f"（服务 {incident.service or '-'}）"
            ),
            severity=incident.severity,
            payload={
                "fingerprint": incident.fingerprint,
                "occurrence_count": incident.occurrence_count or 1,
            },
        )
        payload = message.model_dump(mode="json")
        now = self._now()
        delivery_ids: list[str] = []

        for channel in self._channels:
            key = f"{incident.id}:{event}:{channel}"
            existing = (
                db.query(NotificationDelivery)
                .filter(
                    NotificationDelivery.tenant_id == incident.tenant_id,
                    NotificationDelivery.idempotency_key == key,
                )
                .first()
            )
            if existing is not None:
                delivery_ids.append(existing.id)
                continue

            try:
                with db.begin_nested():
                    delivery = NotificationDelivery(
                        tenant_id=incident.tenant_id,
                        incident_id=incident.id,
                        channel=channel,
                        event=event,
                        idempotency_key=key,
                        status="pending",
                        attempts=0,
                        next_attempt_at=now,
                        payload=payload,
                    )
                    db.add(delivery)
                    db.flush()
                delivery_ids.append(delivery.id)
            except IntegrityError:
                existing = (
                    db.query(NotificationDelivery)
                    .filter(
                        NotificationDelivery.tenant_id == incident.tenant_id,
                        NotificationDelivery.idempotency_key == key,
                    )
                    .first()
                )
                if existing is None:
                    raise
                delivery_ids.append(existing.id)
        return delivery_ids


def notification_job_id(delivery_id: str, attempts: int) -> str:
    """每次尝试使用不同的 job id，避免 Arq result key 阻塞后续重试。"""
    return f"notify:{delivery_id}:{attempts}"


def list_due_delivery_refs(
    db: Session, *, now: datetime, limit: int = 100
) -> list[tuple[str, int]]:
    """查出已到重试时间的 pending 投递，返回 (投递 ID, 已尝试次数)。"""
    rows = (
        db.query(NotificationDelivery)
        .filter(
            NotificationDelivery.status == "pending",
            NotificationDelivery.next_attempt_at <= now,
        )
        .order_by(NotificationDelivery.next_attempt_at)
        .limit(limit)
        .all()
    )
    return [(row.id, row.attempts) for row in rows]


def list_due_delivery_ids(
    db: Session, *, now: datetime, limit: int = 100
) -> list[str]:
    """只返回到期待投递记录的 ID 列表。"""
    return [
        delivery_id
        for delivery_id, _ in list_due_delivery_refs(
            db, now=now, limit=limit
        )
    ]


async def deliver_delivery(
    delivery_id: str,
    *,
    registry: NotificationRegistry,
    max_attempts: int,
    session_factory: SessionScope = session_scope,
    now: Callable[[], datetime] = utcnow,
) -> str:
    """尝试投递一次；返回 sent / pending / dead / missing。"""
    with session_factory() as db:
        row = db.get(NotificationDelivery, delivery_id)
        if row is None:
            return "missing"
        if row.status in {"sent", "dead"}:
            return row.status
        channel_name = row.channel
        message = NotificationMessage.model_validate(row.payload or {})
        row.attempts += 1
        db.commit()

    try:
        channel = registry.get(channel_name)
        await channel.send(message)
    except Exception as exc:  # 渠道错误不应中断其他投递
        with session_factory() as db:
            row = db.get(NotificationDelivery, delivery_id)
            if row is None:
                return "missing"
            row.last_error = str(exc)[:2000]
            status = "dead" if row.attempts >= max_attempts else "pending"
            row.status = status
            if status == "pending":
                row.next_attempt_at = now() + timedelta(
                    seconds=min(2**row.attempts, 300)
                )
            if status == "dead":
                record_audit(
                    db,
                    tenant_id=row.tenant_id,
                    actor="worker",
                    action="notification.dead",
                    resource_type="notification_delivery",
                    resource_id=row.id,
                    detail={
                        "channel": channel_name,
                        "attempts": row.attempts,
                        "last_error": row.last_error,
                    },
                )
            db.commit()
        NOTIFICATION_DELIVERIES.labels(channel_name, status).inc()
        return status

    with session_factory() as db:
        row = db.get(NotificationDelivery, delivery_id)
        if row is None:
            return "missing"
        row.status = "sent"
        row.sent_at = now()
        row.last_error = None
        db.commit()
    NOTIFICATION_DELIVERIES.labels(channel_name, "sent").inc()
    return "sent"


__all__ = [
    "NotificationService",
    "SessionScope",
    "deliver_delivery",
    "list_due_delivery_ids",
    "list_due_delivery_refs",
    "notification_job_id",
]