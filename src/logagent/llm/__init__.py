# -*- coding: utf-8 -*-
"""
@File    : src/logagent/llm/__init__.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : LLM 适配层入口：导出客户端契约、路由、脱敏与数据模型
"""

from __future__ import annotations

from logagent.llm.base import (
    ChatMessage,
    LLMClient,
    LLMError,
    LLMNotConfiguredError,
    LLMRateLimitedError,
    LLMRefusalError,
    LLMResponse,
    LLMTimeoutError,
    ToolCall,
    ToolSpec,
    Usage,
)
from logagent.llm.redact import redact
from logagent.llm.router import ModelRouter, Tier

__all__ = [
    "ChatMessage",
    "LLMClient",
    "LLMError",
    "LLMNotConfiguredError",
    "LLMRateLimitedError",
    "LLMRefusalError",
    "LLMResponse",
    "LLMTimeoutError",
    "ModelRouter",
    "Tier",
    "ToolCall",
    "ToolSpec",
    "Usage",
    "redact",
]
