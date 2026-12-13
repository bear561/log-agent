# -*- coding: utf-8 -*-
"""
@File    : src/logagent/notifications/__init__.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 通知渠道包：消息模型、渠道契约与注册表
"""

from logagent.notifications.base import (
    NotificationChannel,
    NotificationError,
    NotificationMessage,
)
from logagent.notifications.log import LogChannel
from logagent.notifications.registry import (
    NotificationRegistry,
    build_notification_registry,
)
from logagent.notifications.webhook import WebhookChannel

__all__ = [
    "LogChannel",
    "NotificationChannel",
    "NotificationError",
    "NotificationMessage",
    "NotificationRegistry",
    "WebhookChannel",
    "build_notification_registry",
]