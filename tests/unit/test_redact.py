# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_redact.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 敏感信息脱敏规则测试
"""

from logagent.llm.redact import redact


def test_redact_phone():
    assert redact("联系 13812345678 处理") == "联系 [REDACTED:phone] 处理"


def test_redact_email():
    assert "[REDACTED:email]" in redact("user@example.com 报错")


def test_redact_id_card_before_bank_card():
    text = "身份证 110101199003077758 备注"
    result = redact(text)
    assert "[REDACTED:id_card]" in result
    assert "110101199003077758" not in result


def test_redact_bank_card():
    assert "[REDACTED:bank_card]" in redact("卡号 6222021234567890123")


def test_redact_api_key_and_bearer():
    assert "[REDACTED:api_key]" in redact("key=sk-abcdefghijklmnop123456")
    assert "[REDACTED:bearer]" in redact("Authorization: Bearer abcdef1234567890abcdef")


def test_redact_keeps_normal_numbers():
    text = "latency_ms=1200 count=42 port=8000"
    assert redact(text) == text
