# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_signing.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : HMAC 签名测试：往返校验、错误密钥与时间戳容差
"""

from datetime import UTC, datetime, timedelta

import pytest

from logagent.security.signing import (
    SignatureError,
    compute_signature,
    verify_signature,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
BODY = b'{"alerts":[]}'
TS = str(int(NOW.timestamp()))


def test_signature_roundtrip_and_rejection():
    signature = compute_signature("secret", TS, BODY)
    verify_signature("secret", TS, BODY, signature, now=NOW)
    with pytest.raises(SignatureError, match="invalid signature"):
        verify_signature("wrong", TS, BODY, signature, now=NOW)
    with pytest.raises(SignatureError, match="invalid signature"):
        verify_signature("secret", TS, BODY + b"x", signature, now=NOW)


def test_timestamp_tolerance_and_malformed_values():
    signature = compute_signature("secret", TS, BODY)
    with pytest.raises(SignatureError, match="outside tolerance"):
        verify_signature(
            "secret",
            TS,
            BODY,
            signature,
            now=NOW + timedelta(seconds=5),
            tolerance_seconds=1,
        )
    with pytest.raises(SignatureError):
        verify_signature("secret", "not-a-number", BODY, signature, now=NOW)