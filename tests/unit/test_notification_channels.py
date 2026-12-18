# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_notification_channels.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 通知渠道测试：Webhook JSON/HMAC、失败语义与注册表配置
"""

from datetime import UTC, datetime

import httpx
import pytest
import respx

from logagent.config import Settings
from logagent.notifications.base import NotificationError, NotificationMessage
from logagent.notifications.registry import build_notification_registry
from logagent.notifications.webhook import WebhookChannel
from logagent.security.signing import verify_signature


def _message():
    return NotificationMessage(
        event="incident_created",
        tenant_id="t1",
        incident_id="i1",
        title="HighErrorRate",
        text="critical on payment-api",
        severity="critical",
    )


@respx.mock
async def test_webhook_channel_sends_json_and_signature():
    route = respx.post("https://hooks.example/notify").mock(
        return_value=httpx.Response(200)
    )
    channel = WebhookChannel("https://hooks.example/notify", secret="s3cret")
    await channel.send(_message())
    request = route.calls.last.request
    body = request.content
    assert request.headers["content-type"] == "application/json"
    assert b'"incident_id":"i1"' in body
    verify_signature(
        "s3cret",
        request.headers["x-logagent-timestamp"],
        body,
        request.headers["x-logagent-signature"],
        now=datetime.now(UTC),
        tolerance_seconds=300,
    )
    await channel.aclose()


@respx.mock
async def test_webhook_channel_raises_on_non_2xx():
    respx.post("https://hooks.example/notify").mock(
        return_value=httpx.Response(500)
    )
    channel = WebhookChannel("https://hooks.example/notify")
    with pytest.raises(NotificationError, match="500"):
        await channel.send(_message())
    await channel.aclose()


def test_registry_builds_log_and_requires_webhook_url():
    registry = build_notification_registry(
        Settings(_env_file=None, notification_channels=["log"])
    )
    assert registry.get("log").name == "log"
    with pytest.raises(ValueError, match="NOTIFY_WEBHOOK_URL"):
        build_notification_registry(
            Settings(_env_file=None, notification_channels=["webhook"])
        )
    configured = build_notification_registry(
        Settings(
            _env_file=None,
            notification_channels=["webhook"],
            notify_webhook_url="https://hooks.example/notify",
        )
    )
    assert configured.get("webhook").name == "webhook"