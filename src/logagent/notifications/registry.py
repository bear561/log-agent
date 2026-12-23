# -*- coding: utf-8 -*-
"""
@File    : src/logagent/notifications/registry.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 通知渠道注册表与按配置构建
"""

from __future__ import annotations

from logagent.config import Settings
from logagent.notifications.base import NotificationChannel
from logagent.notifications.log import LogChannel
from logagent.notifications.webhook import WebhookChannel


class NotificationRegistry:
    def __init__(
        self, channels: list[NotificationChannel] | None = None
    ) -> None:
        self._channels: dict[str, NotificationChannel] = {
            channel.name: channel for channel in channels or []
        }

    def get(self, name: str) -> NotificationChannel:
        """按名称取通知渠道，不存在时抛 KeyError。"""
        try:
            return self._channels[name]
        except KeyError:
            raise KeyError(f"unknown notification channel: {name}") from None

    def channels(self) -> list[NotificationChannel]:
        """返回已注册的渠道列表。"""
        return list(self._channels.values())

    async def aclose(self) -> None:
        """关闭所有渠道持有的资源。"""
        for channel in self._channels.values():
            await channel.aclose()


def build_notification_registry(settings: Settings) -> NotificationRegistry:
    """按 settings.notification_channels 构建渠道；空列表等价 log。"""
    names = settings.notification_channels or ["log"]
    channels: list[NotificationChannel] = []
    for name in names:
        if name == "log":
            channels.append(LogChannel())
        elif name == "webhook":
            if not settings.notify_webhook_url:
                raise ValueError(
                    "webhook channel requires LOGAGENT_NOTIFY_WEBHOOK_URL"
                )
            channels.append(
                WebhookChannel(
                    settings.notify_webhook_url,
                    secret=settings.notify_webhook_secret,
                    timeout=settings.notification_timeout_seconds,
                )
            )
        else:
            raise ValueError(f"unknown notification channel: {name}")
    return NotificationRegistry(channels)


__all__ = ["NotificationRegistry", "build_notification_registry"]