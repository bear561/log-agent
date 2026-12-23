# -*- coding: utf-8 -*-
"""
@File    : src/logagent/notifications/base.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 通知消息模型与渠道契约
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field


class NotificationMessage(BaseModel):
    """跨渠道统一的通知内容。"""

    event: str
    tenant_id: str
    incident_id: str
    title: str
    text: str
    severity: str
    url: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class NotificationError(RuntimeError):
    """通知发送失败（可重试）。"""


class NotificationChannel(ABC):
    """所有通知渠道需实现的契约。"""

    name: str

    @abstractmethod
    async def send(self, message: NotificationMessage) -> None:
        """发送一条通知；失败应抛 NotificationError 以便重试。"""
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


__all__ = ["NotificationChannel", "NotificationError", "NotificationMessage"]