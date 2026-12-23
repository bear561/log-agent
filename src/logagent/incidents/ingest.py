# -*- coding: utf-8 -*-
"""
@File    : src/logagent/incidents/ingest.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警入库：幂等、指纹去重、风暴抑制、审计与通知落库
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from logagent.config import Settings
from logagent.incidents.dedupe import DedupeDecision, IncidentSnapshot, decide
from logagent.incidents.fingerprint import compute_fingerprint
from logagent.incidents.normalize import normalize_alerts
from logagent.models.alert import (
    AlertDecision,
    IncidentStatus,
    IngestBatchResult,
    IngestOutcome,
)
from logagent.models.incident import AlertPayload
from logagent.notifications.service import NotificationService
from logagent.observability.audit import record_audit
from logagent.storage.models import AlertEvent, Incident
from logagent.utils.time import ensure_utc, utcnow

_DECISION_VALUE = {
    "create": AlertDecision.CREATED.value,
    "dedupe": AlertDecision.DEDUPED.value,
    "suppress": AlertDecision.SUPPRESSED.value,
}

# 进程内按 (tenant, fingerprint) 串行化；Postgres 另有事务级 advisory lock 覆盖多进程。
_fingerprint_locks: dict[tuple[str, str], threading.Lock] = {}
_fingerprint_locks_guard = threading.Lock()


def _as_utc(value: datetime) -> datetime:
    """SQLite 读回的时间可能不带时区；统一补 UTC。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _canonical_key(provider: str, alert: AlertPayload) -> str:
    """对告警关键字段（排除 raw）做稳定序列化并取 SHA-1，用于内容追踪。"""
    canonical = json.dumps(
        alert.model_dump(mode="json", exclude={"raw"}),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha1(
        f"{provider}:{canonical}".encode()
    ).hexdigest()


def _title(alert: AlertPayload) -> str:
    """生成展示标题「告警名 @ 服务名」，超长截断到 512 字符。"""
    title = f"{alert.name} @ {alert.service}" if alert.service else alert.name
    return title[:512]


class AlertIngestService:
    """把一次 Webhook 的告警写为事故、事件、审计与待通知记录。"""

    def __init__(
        self,
        settings: Settings,
        notifications: NotificationService | None = None,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._notifications = notifications or NotificationService(
            settings.notification_channels, now=clock
        )

    def ingest(
        self,
        db: Session,
        *,
        tenant_id: str,
        provider: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
        actor: str = "webhook",
        ip: str | None = None,
    ) -> IngestBatchResult:
        """逐条处理本批告警：幂等命中直接回放，否则在事务内完成去重/建单/通知。"""
        now = ensure_utc(self._clock())
        alerts = normalize_alerts(
            provider,
            payload,
            now=now,
            max_alerts=self._settings.alert_max_per_payload,
        )
        window = timedelta(minutes=self._settings.alert_dedupe_window_minutes)

        results: list[IngestOutcome] = []
        delivery_ids: list[str] = []

        for index, alert in enumerate(alerts):
            key = self._idempotency_key(provider, alert, idempotency_key, index)
            existing_event = self._find_event(db, tenant_id, key)
            if existing_event is not None:
                results.append(
                    self._replay_outcome(
                        db, existing_event, tenant_id, actor, ip
                    )
                )
                continue

            try:
                with db.begin_nested():
                    outcome, ids = self._ingest_one(
                        db,
                        tenant_id=tenant_id,
                        provider=provider,
                        alert=alert,
                        idempotency_key=key,
                        now=now,
                        window=window,
                        actor=actor,
                        ip=ip,
                    )
                    db.flush()
            except IntegrityError:
                event = self._find_event(db, tenant_id, key)
                if event is None:
                    raise
                outcome = self._replay_outcome(
                    db, event, tenant_id, actor, ip
                )
                ids = []
            results.append(outcome)
            delivery_ids.extend(ids)

        return IngestBatchResult(
            received=len(alerts), results=results, delivery_ids=delivery_ids
        )

    def _idempotency_key(
        self,
        provider: str,
        alert: AlertPayload,
        header_key: str | None,
        index: int,
    ) -> str:
        """优先使用调用方幂等头，否则生成一次性 key 交由指纹去重合并。"""
        base = (header_key or "").strip()
        if base:
            return f"{base[:100]}:{index}"
        # 无幂等头时每次投递都视为一次告警，由指纹去重合并；
        # 内容哈希只用于排查，不能作为永久 replay 依据（否则去重/风暴/窗口失效）。
        content = _canonical_key(provider, alert)[:40]
        return f"auto:{content}:{uuid4().hex}"

    def _find_event(
        self, db: Session, tenant_id: str, idempotency_key: str
    ) -> AlertEvent | None:
        """按租户 + 幂等键查询已落库的告警事件。"""
        return (
            db.query(AlertEvent)
            .filter(
                AlertEvent.tenant_id == tenant_id,
                AlertEvent.idempotency_key == idempotency_key,
            )
            .first()
        )

    def _replay_outcome(
        self,
        db: Session,
        event: AlertEvent,
        tenant_id: str,
        actor: str,
        ip: str | None,
    ) -> IngestOutcome:
        """幂等命中时回放既有结果，并记录 replay 审计。"""
        incident = db.get(Incident, event.incident_id)
        record_audit(
            db,
            tenant_id=tenant_id,
            actor=actor,
            action="alert.received",
            resource_type="alert_event",
            resource_id=event.id,
            detail={
                "provider": event.provider,
                "fingerprint": event.fingerprint,
                "decision": AlertDecision.REPLAY.value,
            },
            ip=ip,
        )
        record_audit(
            db,
            tenant_id=tenant_id,
            actor=actor,
            action="alert.replay",
            resource_type="alert_event",
            resource_id=event.id,
            detail={
                "provider": event.provider,
                "fingerprint": event.fingerprint,
                "idempotency_key": event.idempotency_key,
            },
            ip=ip,
        )
        return IngestOutcome(
            incident_id=event.incident_id,
            fingerprint=event.fingerprint,
            decision=AlertDecision.REPLAY,
            status=incident.status if incident else "unknown",
            occurrence_count=incident.occurrence_count if incident else 0,
        )

    def _latest_incident(
        self, db: Session, tenant_id: str, fingerprint: str
    ) -> Incident | None:
        """取该指纹最近活跃的事故，作为去重/风暴判定的基线。"""
        return (
            db.query(Incident)
            .filter(
                Incident.tenant_id == tenant_id,
                Incident.fingerprint == fingerprint,
            )
            .order_by(Incident.last_seen_at.desc())
            .first()
        )

    @staticmethod
    def _lock_fingerprint_row(
        db: Session, tenant_id: str, fingerprint: str
    ) -> None:
        """Postgres 下按指纹加事务级 advisory lock，覆盖多进程写入。

        SQLite/测试环境无 advisory lock，由进程内锁串行化。
        """
        bind = db.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            db.execute(
                text(
                    "SELECT pg_advisory_xact_lock("
                    "hashtextextended(:key, 0))"
                ),
                {"key": f"{tenant_id}:{fingerprint}"},
            )

    @staticmethod
    def _snapshot(incident: Incident) -> IncidentSnapshot:
        """把 ORM 事故转成去重决策使用的只读快照，并统一时间时区。"""
        return IncidentSnapshot(
            id=incident.id,
            status=incident.status,
            severity=incident.severity,
            occurrence_count=incident.occurrence_count,
            storm_count=incident.storm_count,
            storm_window_start=_as_utc(incident.storm_window_start),
            last_seen_at=_as_utc(incident.last_seen_at),
            window_start=_as_utc(incident.window_start),
            window_end=_as_utc(incident.window_end),
        )

    def _ingest_one(
        self,
        db: Session,
        *,
        tenant_id: str,
        provider: str,
        alert: AlertPayload,
        idempotency_key: str,
        now: datetime,
        window: timedelta,
        actor: str,
        ip: str | None,
    ) -> tuple[IngestOutcome, list[str]]:
        """在进程内锁 + Postgres advisory lock 下串行处理同一指纹的告警。"""
        fingerprint = compute_fingerprint(tenant_id, alert)
        lock_key = (tenant_id, fingerprint)
        with _fingerprint_locks_guard:
            lock = _fingerprint_locks.setdefault(lock_key, threading.Lock())
        with lock:
            self._lock_fingerprint_row(db, tenant_id, fingerprint)
            return self._ingest_one_locked(
                db,
                tenant_id=tenant_id,
                provider=provider,
                alert=alert,
                idempotency_key=idempotency_key,
                now=now,
                window=window,
                actor=actor,
                ip=ip,
                fingerprint=fingerprint,
            )

    def _ingest_one_locked(
        self,
        db: Session,
        *,
        tenant_id: str,
        provider: str,
        alert: AlertPayload,
        idempotency_key: str,
        now: datetime,
        window: timedelta,
        actor: str,
        ip: str | None,
        fingerprint: str,
    ) -> tuple[IngestOutcome, list[str]]:
        """执行去重决策、写入事件/审计，并在建单或风暴开始时生成通知任务。"""
        existing = self._latest_incident(db, tenant_id, fingerprint)
        snapshot = self._snapshot(existing) if existing is not None else None
        decision = decide(
            snapshot,
            alert,
            now=now,
            dedupe_window=window,
            storm_threshold=self._settings.alert_storm_threshold,
        )

        incident = self._apply_decision(
            db,
            existing=existing,
            decision=decision,
            tenant_id=tenant_id,
            provider=provider,
            alert=alert,
            fingerprint=fingerprint,
            now=now,
        )

        db.add(
            AlertEvent(
                tenant_id=tenant_id,
                provider=provider[:64],
                idempotency_key=idempotency_key[:128],
                fingerprint=fingerprint,
                incident_id=incident.id,
                source_event_key=(
                    alert.event_key[:128] if alert.event_key else None
                ),
                decision=_DECISION_VALUE[decision.action],
                payload=alert.model_dump(mode="json"),
                received_at=now,
            )
        )

        record_audit(
            db,
            tenant_id=tenant_id,
            actor=actor,
            action="alert.received",
            resource_type="incident",
            resource_id=incident.id,
            detail={
                "provider": provider,
                "fingerprint": fingerprint,
                "decision": decision.action,
                "alert_status": alert.status,
                "service": alert.service,
            },
            ip=ip,
        )
        audit_action = {
            "create": "incident.created",
            "dedupe": "alert.deduped",
            "suppress": "alert.suppressed",
        }[decision.action]
        record_audit(
            db,
            tenant_id=tenant_id,
            actor=actor,
            action=audit_action,
            resource_type="incident",
            resource_id=incident.id,
            detail={
                "fingerprint": fingerprint,
                "occurrence_count": decision.occurrence_count,
                "storm_count": decision.storm_count,
            },
            ip=ip,
        )

        delivery_ids: list[str] = []
        if decision.action == "create":
            delivery_ids.extend(
                self._notifications.create_for_incident(
                    db, incident, event="incident_created"
                )
            )
        if decision.storm_started and incident.storm_notified_at is None:
            delivery_ids.extend(
                self._notifications.create_for_incident(
                    db, incident, event="storm_detected"
                )
            )
            incident.storm_notified_at = now

        db.flush()
        return (
            IngestOutcome(
                incident_id=incident.id,
                fingerprint=fingerprint,
                decision=AlertDecision(_DECISION_VALUE[decision.action]),
                status=incident.status,
                occurrence_count=decision.occurrence_count,
                storm=decision.action == "suppress",
            ),
            delivery_ids,
        )

    def _apply_decision(
        self,
        db: Session,
        *,
        existing: Incident | None,
        decision: DedupeDecision,
        tenant_id: str,
        provider: str,
        alert: AlertPayload,
        fingerprint: str,
        now: datetime,
    ) -> Incident:
        """按决策新建事故或更新既有事故；新风暴窗口会重置已通知标记。"""
        if decision.action == "create" or existing is None:
            incident = Incident(
                tenant_id=tenant_id,
                fingerprint=fingerprint,
                service=alert.service,
                title=_title(alert),
                status=IncidentStatus.OPEN.value,
                severity=decision.severity,
                window_start=decision.window_start,
                window_end=decision.window_end,
                occurrence_count=decision.occurrence_count,
                storm_count=decision.storm_count,
                storm_window_start=decision.storm_window_start,
                last_seen_at=now,
                alert_name=alert.name[:255],
                source=provider[:64],
                labels=alert.labels,
                annotations=alert.annotations,
                raw_alert=alert.raw,
            )
            db.add(incident)
            db.flush()
            return incident

        if decision.storm_count == 1:
            # 新的风暴窗口：允许下一次风暴再次发送一次摘要。
            existing.storm_notified_at = None
        existing.occurrence_count = decision.occurrence_count
        existing.storm_count = decision.storm_count
        existing.storm_window_start = decision.storm_window_start
        existing.window_start = decision.window_start
        existing.window_end = decision.window_end
        existing.severity = decision.severity
        existing.last_seen_at = now
        existing.alert_name = alert.name[:255]
        existing.source = provider[:64]
        existing.labels = alert.labels
        existing.annotations = alert.annotations
        existing.raw_alert = alert.raw
        db.flush()
        return existing


__all__ = ["AlertIngestService"]