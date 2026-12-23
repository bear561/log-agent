# -*- coding: utf-8 -*-
"""
@File    : src/logagent/notifications/log.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 日志通知渠道：开发环境与降级路径
"""

from __future__ import annotations

import structlog

from logagent.notifications.base import NotificationChannel, NotificationMessage

logger = structlog.get_logger(__name__)


class LogChannel(NotificationChannel):
    name = "log"

    async def send(self, message: NotificationMessage) -> None:
        """把通知内容写入结构化日志（开发环境与降级路径）。"""
        logger.info(
            "notification.sent",
            notification=message.model_dump(mode="json"),
        )


__all__ = ["LogChannel"]