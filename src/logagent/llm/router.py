# -*- coding: utf-8 -*-
"""
@File    : src/logagent/llm/router.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 模型路由：按协议与档位选择模型，支持降级与覆盖
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from logagent.config import Settings
from logagent.llm.anthropic_client import AnthropicClient
from logagent.llm.base import (
    ChatMessage,
    LLMClient,
    LLMError,
    LLMNotConfiguredError,
    LLMResponse,
    ToolSpec,
)
from logagent.llm.openai_compat import OpenAICompatClient
from logagent.observability.metrics import LLM_REQUESTS, LLM_TOKENS

Tier = Literal["cheap", "strong"]

_NOT_CONFIGURED_HINT = (
    "LLM 未配置：请设置 LOGAGENT_LLM_API_KEY 与 LOGAGENT_LLM_MODEL"
    "（OpenAI 兼容端点还需 LOGAGENT_LLM_BASE_URL；"
    "Anthropic 协议设置 LOGAGENT_LLM_PROTOCOL=anthropic）"
)


class ModelRouter:
    """两级模型路由：规划/归一化用便宜模型，推理用强模型。

    协议由配置决定；两种适配器暴露相同的契约。
    当前仅按全局配置路由，未实现租户级模型覆盖。
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._clients: dict[Tier, LLMClient] = {}

    @property
    def configured(self) -> bool:
        return bool(self._settings.llm_api_key and self._settings.llm_model)

    def model_for(self, tier: Tier) -> str:
        """返回档位对应模型名：cheap 配置了专用模型则用之，否则统一用主模型。"""
        settings = self._settings
        if tier == "cheap" and settings.llm_cheap_model:
            return settings.llm_cheap_model
        return settings.llm_model or ""

    def client_for(self, tier: Tier) -> LLMClient:
        """按 tier 懒加载并缓存对应协议客户端；未配置时抛 LLMNotConfiguredError。"""
        # 客户端按 tier 懒加载并缓存，避免重复建连
        if not self.configured:
            raise LLMNotConfiguredError(_NOT_CONFIGURED_HINT)
        if tier not in self._clients:
            settings = self._settings
            model = self.model_for(tier)
            if settings.llm_protocol == "anthropic":
                client: LLMClient = AnthropicClient(
                    api_key=settings.llm_api_key or "",
                    model=model,
                    base_url=settings.llm_base_url,
                    timeout=settings.llm_timeout_seconds,
                    max_retries=settings.llm_max_retries,
                    effort=settings.llm_effort,
                )
            else:
                client = OpenAICompatClient(
                    api_key=settings.llm_api_key or "",
                    model=model,
                    base_url=settings.llm_base_url,
                    timeout=settings.llm_timeout_seconds,
                    max_retries=settings.llm_max_retries,
                )
            self._clients[tier] = client
        return self._clients[tier]

    async def complete(
        self,
        tier: Tier,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolSpec] | None = None,
        max_tokens: int = 16000,
        json_mode: bool = False,
    ) -> LLMResponse:
        """按档位发起补全并记录请求数、错误数与 token 指标。"""
        client = self.client_for(tier)
        try:
            response = await client.complete(
                messages, tools=tools, max_tokens=max_tokens, json_mode=json_mode
            )
        except LLMError as exc:
            LLM_REQUESTS.labels(tier, type(exc).__name__).inc()
            raise
        LLM_REQUESTS.labels(tier, "ok").inc()
        LLM_TOKENS.labels(tier, "in").inc(response.usage.tokens_in)
        LLM_TOKENS.labels(tier, "out").inc(response.usage.tokens_out)
        return response

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()


__all__ = ["ModelRouter", "Tier"]
