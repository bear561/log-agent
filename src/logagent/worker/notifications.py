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
from logagent.notifications.service import (
    deliver_delivery,
    list_due_delivery_refs,
    notification_job_id,
)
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


def _due_refs() -> list[tuple[str, int]]:
    """扫描数据库中到期的待投递记录（供线程内调用）。"""
    with session_scope() as session:
        return list_due_delivery_refs(session, now=utcnow())


async def retry_pending_notifications(ctx: dict[str, Any]) -> None:
    """Cron：把到期未投递的记录重新入队。

    job id 带 attempts，避免上一次完成的 result key（keep_result）
    阻塞同一投递的重试。
    """
    refs = await asyncio.to_thread(_due_refs)
    for delivery_id, attempts in refs:
        await ctx["redis"].enqueue_job(
            "deliver_notification",
            delivery_id,
            _job_id=notification_job_id(delivery_id, attempts),
        )
    if refs:
        logger.info("notification.retry_enqueued", count=len(refs))


__all__ = ["deliver_notification", "retry_pending_notifications"]