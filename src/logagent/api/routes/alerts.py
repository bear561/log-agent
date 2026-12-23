# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/alerts.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警 Webhook 路由：大小限制、HMAC、令牌桶、归一化入库与通知投递
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from logagent.api.deps import tenant_id
from logagent.api.queue import enqueue_job
from logagent.config import get_settings
from logagent.incidents.ingest import AlertIngestService
from logagent.incidents.normalize import AlertNormalizationError
from logagent.incidents.ratelimit import TenantRateLimiter
from logagent.notifications.service import (
    NotificationService,
    notification_job_id,
)
from logagent.observability.audit import record_audit
from logagent.observability.metrics import ALERT_INGESTION, INCIDENT_REANALYSIS
from logagent.security.signing import SignatureError, verify_signature
from logagent.storage.db import get_db

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/v1/alerts", tags=["alerts"])

_rate_limiter: TenantRateLimiter | None = None


def _declared_too_large(content_length: str | None, limit: int) -> bool:
    """在读取 body 前按 Content-Length 拒绝，避免无界缓冲。"""
    if not content_length:
        return False
    try:
        declared = int(content_length)
    except ValueError:
        return False
    return declared > limit


def allow_alert(tenant: str) -> bool:
    """租户级令牌桶；模块级单例，测试可 monkeypatch。"""
    global _rate_limiter
    if _rate_limiter is None:
        settings = get_settings()
        _rate_limiter = TenantRateLimiter(
            capacity=settings.alert_rate_limit_burst,
            refill_per_second=settings.alert_rate_limit_per_minute / 60,
        )
    return _rate_limiter.allow(tenant)


@router.post("/{provider}", status_code=202)
async def ingest_alert(
    provider: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """校验大小、限流与签名，归一化入库后异步投递通知与自动分析任务。"""
    settings = get_settings()
    if _declared_too_large(
        request.headers.get("content-length"),
        settings.webhook_max_body_bytes,
    ):
        raise HTTPException(status_code=413, detail="webhook body too large")
    body = await request.body()
    if len(body) > settings.webhook_max_body_bytes:
        raise HTTPException(status_code=413, detail="webhook body too large")
    if not allow_alert(tenant):
        raise HTTPException(
            status_code=429,
            detail="alert rate limit exceeded",
            headers={"Retry-After": "60"},
        )

    timestamp = request.headers.get("X-Logagent-Timestamp")
    signature = request.headers.get("X-Logagent-Signature")
    if settings.webhook_secret:
        if not timestamp or not signature:
            raise HTTPException(
                status_code=401, detail="missing signature headers"
            )
        try:
            verify_signature(
                settings.webhook_secret,
                timestamp,
                body,
                signature,
                now=datetime.now(UTC),
                tolerance_seconds=settings.webhook_signature_tolerance_seconds,
            )
        except SignatureError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
    elif settings.is_prod:
        raise HTTPException(
            status_code=503, detail="webhook secret not configured"
        )

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(
            status_code=400, detail=f"invalid JSON: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")

    service = AlertIngestService(
        settings, NotificationService(settings.notification_channels)
    )
    try:
        result = service.ingest(
            db,
            tenant_id=tenant,
            provider=provider,
            payload=payload,
            idempotency_key=request.headers.get(
                "X-Logagent-Idempotency-Key"
            ),
            actor="webhook",
            ip=request.client.host if request.client else None,
        )
        if settings.webhook_secret is None and not settings.is_prod:
            record_audit(
                db,
                tenant_id=tenant,
                actor="webhook",
                action="webhook.signature_skipped",
                resource_type="webhook",
                resource_id=provider,
                detail={"provider": provider},
                ip=request.client.host if request.client else None,
            )
        db.commit()
    except AlertNormalizationError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise

    for delivery_id in result.delivery_ids:
        try:
            await enqueue_job(
                "deliver_notification",
                delivery_id,
                job_id=notification_job_id(delivery_id, 0),
            )
        except Exception:
            logger.warning(
                "notification.enqueue_failed", delivery_id=delivery_id
            )

    if settings.llm_api_key and settings.llm_model:
        for outcome in result.results:
            if outcome.decision.value != "created":
                continue
            try:
                await enqueue_job(
                    "analyze_incident",
                    tenant,
                    outcome.incident_id,
                    job_id=f"analyze:{outcome.incident_id}",
                )
                INCIDENT_REANALYSIS.labels("alert_created").inc()
            except Exception:
                logger.warning(
                    "incident.analysis_enqueue_failed",
                    incident_id=outcome.incident_id,
                )

    for outcome in result.results:
        ALERT_INGESTION.labels(provider, outcome.decision.value).inc()

    return result.model_dump()


__all__ = ["allow_alert", "router"]