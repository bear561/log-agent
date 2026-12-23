# -*- coding: utf-8 -*-
"""
@File    : src/logagent/llm/anthropic_client.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Anthropic 适配器：消息/工具转换、流式调用与拒绝处理
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from anthropic import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncAnthropic,
    RateLimitError,
)

from logagent.llm.base import (
    ChatMessage,
    LLMClient,
    LLMError,
    LLMRateLimitedError,
    LLMRefusalError,
    LLMResponse,
    LLMTimeoutError,
    ToolCall,
    ToolSpec,
    Usage,
)

# 支持自适应思考 + output_config.effort 的模型系列
_ADAPTIVE_PREFIXES = (
    "claude-fable-5",
    "claude-mythos-5",
    "claude-opus-5",
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-opus-4-6",
    "claude-sonnet-5",
    "claude-sonnet-4-6",
    "claude-haiku-5",
)

# 接受服务端拒答回退 beta（标量 "default" 形式）的模型
_FALLBACK_PREFIXES = (
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-mythos-5-2",
    "claude-mythos-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
)


def _supports_adaptive(model: str) -> bool:
    return model.startswith(_ADAPTIVE_PREFIXES)


def _supports_fallbacks(model: str) -> bool:
    return model.startswith(_FALLBACK_PREFIXES)


def to_anthropic_messages(
    messages: Sequence[ChatMessage],
) -> tuple[str, list[dict[str, Any]]]:
    """拆出 system 提示词，并转换为 Anthropic 内容块。

    连续的工具结果会合并进同一条 user 消息，这是 Anthropic API 对并行工具调用的要求。
    """
    system_parts: list[str] = []
    converted: list[dict[str, Any]] = []
    pending_tool_results: list[dict[str, Any]] = []

    def flush_tool_results() -> None:
        if pending_tool_results:
            converted.append({"role": "user", "content": list(pending_tool_results)})
            pending_tool_results.clear()

    for message in messages:
        if message.role == "system":
            system_parts.append(message.content)
            continue
        if message.role == "tool":
            pending_tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": message.tool_call_id or "",
                    "content": message.content,
                }
            )
            continue
        flush_tool_results()
        if message.role == "assistant" and message.tool_calls:
            blocks: list[dict[str, Any]] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            blocks.extend(
                {
                    "type": "tool_use",
                    "id": call.id,
                    "name": call.name,
                    "input": call.arguments,
                }
                for call in message.tool_calls
            )
            converted.append({"role": "assistant", "content": blocks})
        else:
            converted.append({"role": message.role, "content": message.content})
    flush_tool_results()
    return "\n\n".join(system_parts), converted


def to_anthropic_tools(tools: Sequence[ToolSpec]) -> list[dict[str, Any]]:
    """把内部工具定义转为 Anthropic Tools API 格式。"""
    return [
        {"name": tool.name, "description": tool.description, "input_schema": tool.parameters}
        for tool in tools
    ]


class AnthropicClient(LLMClient):
    """官方 Anthropic Messages API 适配器。"""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout: float = 60.0,
        max_retries: int = 1,
        effort: str = "medium",
        client: AsyncAnthropic | None = None,
    ) -> None:
        self.model = model
        self._effort = effort
        self._client = client or AsyncAnthropic(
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
        """调用 Anthropic Messages API（必要时启用 adaptive thinking 与拒答回退）。"""
        system, converted = to_anthropic_messages(messages)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": converted,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = to_anthropic_tools(tools)
        if _supports_adaptive(self.model):
            kwargs["thinking"] = {"type": "adaptive"}
            kwargs["output_config"] = {"effort": self._effort}

        try:
            if _supports_fallbacks(self.model):
                # 服务端拒答回退：策略拒绝时，API 会在同一次调用中改用回退模型重跑
                response = await self._client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                    **kwargs,
                )
            else:
                response = await self._client.messages.create(**kwargs)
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

        if response.stop_reason == "refusal":
            category = None
            if response.stop_details is not None:
                category = getattr(response.stop_details, "category", None)
            raise LLMRefusalError(f"模型拒绝回答（类别: {category or '未知'}）")

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                arguments = block.input if isinstance(block.input, dict) else {}
                tool_calls.append(
                    ToolCall(id=block.id, name=block.name, arguments=arguments)
                )

        return LLMResponse(
            text="\n".join(text_parts),
            tool_calls=tool_calls,
            usage=Usage(
                tokens_in=response.usage.input_tokens or 0,
                tokens_out=response.usage.output_tokens or 0,
            ),
            model=response.model or self.model,
            stop_reason=response.stop_reason,
        )

    async def aclose(self) -> None:
        await self._client.close()


__all__ = ["AnthropicClient", "to_anthropic_messages", "to_anthropic_tools"]
