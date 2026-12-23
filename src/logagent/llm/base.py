# -*- coding: utf-8 -*-
"""
@File    : src/logagent/llm/base.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : LLM 抽象契约：消息、工具、用量数据模型与错误类型
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    """模型请求的归一化工具调用。"""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ChatMessage(BaseModel):
    """与供应商无关的对话消息。

    ``role="tool"`` 的消息携带工具结果，必须设置 ``tool_call_id``；
    assistant 消息可同时携带文本与 ``tool_calls``。
    """

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None


class ToolSpec(BaseModel):
    """与供应商无关的工具定义（JSON Schema 参数）。"""

    name: str
    description: str
    parameters: dict[str, Any]


class Usage(BaseModel):
    tokens_in: int = 0
    tokens_out: int = 0


class LLMResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    model: str = ""
    stop_reason: str | None = None


class LLMError(Exception):
    """LLM 异常基类。``transient`` 标记可重试的瞬时失败。"""

    transient: bool = False

    def __init__(self, message: str, *, transient: bool | None = None) -> None:
        super().__init__(message)
        if transient is not None:
            self.transient = transient


class LLMNotConfiguredError(LLMError):
    """未配置 API Key / 模型。不可重试。"""


class LLMRateLimitedError(LLMError):
    transient = True


class LLMTimeoutError(LLMError):
    transient = True


class LLMRefusalError(LLMError):
    """模型因安全原因拒绝请求。不可重试。"""


class LLMClient(ABC):
    """所有协议适配器需实现的契约。"""

    model: str

    @abstractmethod
    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolSpec] | None = None,
        max_tokens: int = 16000,
        json_mode: bool = False,
    ) -> LLMResponse:
        """执行一次模型补全；各协议适配器实现具体调用与错误映射。"""
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


__all__ = [
    "ChatMessage",
    "LLMClient",
    "LLMError",
    "LLMNotConfiguredError",
    "LLMRateLimitedError",
    "LLMRefusalError",
    "LLMResponse",
    "LLMTimeoutError",
    "ToolCall",
    "ToolSpec",
    "Usage",
]
