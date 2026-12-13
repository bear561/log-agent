# -*- coding: utf-8 -*-
"""
@File    : src/logagent/worker/notifications.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 通知投递 worker：单条投递与到期重试扫描
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog

from logagent.config import get_settings
from logagent.notifications.registry import build_notification_registry
from logagent.notifications.service import deliver_delivery, list_due_delivery_ids
from logagent.storage.db import session_scope
from logagent.utils.time import utcnow

logger = structlog.get_logger(__name__)


async def deliver_notification(ctx: dict[str, Any], delivery_id: str) -> None:
    """Arq 任务：投递一条通知。业务失败已落库，异常交给 Arq 重试。"""
    settings = get_settings()
    registry = build_notification_registry(settings)
    try:
        await deliver_delivery(
            delivery_id,
            registry=registry,
            max_attempts=settings.notification_max_attempts,
        )
    finally:
        await registry.aclose()


def _due_ids() -> list[str]:
    with session_scope() as session:
        return list_due_delivery_ids(session, now=utcnow())


async def retry_pending_notifications(ctx: dict[str, Any]) -> None:
    """Cron：把到期未投递的记录重新入队，job_id 去重。"""
    ids = await asyncio.to_thread(_due_ids)
    for delivery_id in ids:
        await ctx["redis"].enqueue_job(
            "deliver_notification", delivery_id, _job_id=f"notify:{delivery_id}"
        )
    if ids:
        logger.info("notification.retry_enqueued", count=len(ids))


__all__ = ["deliver_notification", "retry_pending_notifications"]