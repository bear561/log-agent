# -*- coding: utf-8 -*-
"""
@File    : src/logagent/security/signing.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Webhook HMAC-SHA256 签名：时间戳容差与常量时间比较
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime


class SignatureError(ValueError):
    """签名缺失、过期或不匹配。"""


def compute_signature(secret: str, timestamp: str, body: bytes) -> str:
    """计算 `sha256 HMAC(secret, "{timestamp}." + body)`。"""
    mac = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode() + body,
        hashlib.sha256,
    )
    return f"sha256={mac.hexdigest()}"


def verify_signature(
    secret: str,
    timestamp: str,
    body: bytes,
    signature: str,
    *,
    now: datetime,
    tolerance_seconds: int = 300,
) -> None:
    """校验时间戳窗口与 HMAC；失败抛 SignatureError。"""
    try:
        sent_at = int(timestamp)
    except (TypeError, ValueError) as exc:
        raise SignatureError("invalid timestamp") from exc

    if abs(now.timestamp() - sent_at) > tolerance_seconds:
        raise SignatureError("timestamp outside tolerance")

    expected = compute_signature(secret, timestamp, body)
    if not hmac.compare_digest(expected, signature):
        raise SignatureError("invalid signature")


__all__ = ["SignatureError", "compute_signature", "verify_signature"]