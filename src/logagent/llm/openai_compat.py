# -*- coding: utf-8 -*-
"""
@File    : src/logagent/llm/openai_compat.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : OpenAI 兼容协议适配器（OpenAI、DeepSeek 等）
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    RateLimitError,
)

from logagent.llm.base import (
    ChatMessage,
    LLMClient,
    LLMError,
    LLMRateLimitedError,
    LLMResponse,
    LLMTimeoutError,
    ToolCall,
    ToolSpec,
    Usage,
)


def to_openai_messages(messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    """把内部消息模型转为 OpenAI Chat Completions 消息格式。"""
    converted: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id or "",
                    "content": message.content,
                }
            )
            continue
        payload: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.role == "assistant" and message.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    },
                }
                for call in message.tool_calls
            ]
        converted.append(payload)
    return converted


def to_openai_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    """把内部工具定义转为 OpenAI function calling 格式。"""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools
    ]


class OpenAICompatClient(LLMClient):
    """OpenAI 兼容端点适配器（DeepSeek / Qwen / Kimi / GLM / vLLM）。"""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout: float = 60.0,
        max_retries: int = 1,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.model = model
        self._client = client or AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
        )

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolSpec] | None = None,
        max_tokens: int = 16000,
        json_mode: bool = False,
    ) -> LLMResponse:
        """调用 chat.completions 并归一化文本、工具调用与用量；错误映射为 LLMError 子类。"""
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages),
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = to_openai_tools(tools)
            kwargs["tool_choice"] = "auto"
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        try:
            response = await self._client.chat.completions.create(**kwargs)
        except RateLimitError as exc:
            raise LLMRateLimitedError(f"LLM 限流: {exc}") from exc
        except APITimeoutError as exc:
            raise LLMTimeoutError(f"LLM 超时: {exc}") from exc
        except APIConnectionError as exc:
            raise LLMTimeoutError(f"LLM 连接失败: {exc}", transient=True) from exc
        except APIStatusError as exc:
            raise LLMError(
                f"LLM 接口错误 ({exc.status_code}): {exc.message}",
                transient=exc.status_code >= 500,
            ) from exc

        choice = response.choices[0]
        message = choice.message
        tool_calls: list[ToolCall] = []
        for call in message.tool_calls or []:
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            tool_calls.append(
                ToolCall(id=call.id, name=call.function.name, arguments=arguments)
            )

        usage = Usage()
        if response.usage is not None:
            usage = Usage(
                tokens_in=response.usage.prompt_tokens or 0,
                tokens_out=response.usage.completion_tokens or 0,
            )
        return LLMResponse(
            text=message.content or "",
            tool_calls=tool_calls,
            usage=usage,
            model=response.model or self.model,
            stop_reason=choice.finish_reason,
        )

    async def aclose(self) -> None:
        await self._client.close()


__all__ = ["OpenAICompatClient", "to_openai_messages", "to_openai_tools"]
