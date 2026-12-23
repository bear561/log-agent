# -*- coding: utf-8 -*-
"""
@File    : src/logagent/notifications/webhook.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Webhook 通知渠道：JSON 投递与可选 HMAC 签名
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx

from logagent.notifications.base import (
    NotificationChannel,
    NotificationError,
    NotificationMessage,
)
from logagent.security.signing import compute_signature


class WebhookChannel(NotificationChannel):
    name = "webhook"

    def __init__(
        self,
        url: str,
        *,
        secret: str | None = None,
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = url
        self._secret = secret
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None

    async def send(self, message: NotificationMessage) -> None:
        """POST 通知 JSON；配置 secret 时附加时间戳与 HMAC 签名头。"""
        body = json.dumps(
            message.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._secret:
            timestamp = str(int(datetime.now(UTC).timestamp()))
            headers["X-Logagent-Timestamp"] = timestamp
            headers["X-Logagent-Signature"] = compute_signature(
                self._secret, timestamp, body
            )

        try:
            response = await self._client.post(
                self._url, content=body, headers=headers
            )
        except httpx.HTTPError as exc:
            raise NotificationError(f"webhook request failed: {exc}") from exc

        if not 200 <= response.status_code < 300:
            raise NotificationError(
                f"webhook returned {response.status_code}"
            )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


__all__ = ["WebhookChannel"]