# -*- coding: utf-8 -*-
"""
@File    : src/logagent/llm/redact.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 发送前敏感信息脱敏：手机、邮箱、证件、银行卡与密钥
"""

from __future__ import annotations

import re

# 顺序敏感：先匹配更长/结构化的标识，避免被更宽泛的规则部分吞掉
# （如 18 位身份证号 vs 16-19 位银行卡号）。
_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("id_card", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("bank_card", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}")),
]


def redact(text: str) -> str:
    """脱敏 PII 与密钥。在调用 LLM 前、持久化前都要执行。"""
    for name, pattern in _RULES:
        text = pattern.sub(f"[REDACTED:{name}]", text)
    return text


__all__ = ["redact"]
