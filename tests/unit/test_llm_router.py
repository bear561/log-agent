# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_llm_router.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 模型路由测试：协议选择、档位降级与模型覆盖
"""

import pytest

from logagent.config import Settings
from logagent.llm.anthropic_client import AnthropicClient
from logagent.llm.base import LLMNotConfiguredError
from logagent.llm.openai_compat import OpenAICompatClient
from logagent.llm.router import ModelRouter


def _settings(**kwargs) -> Settings:
    base = {"environment": "test", "llm_api_key": "test-key", "llm_model": "strong-m"}
    base.update(kwargs)
    return Settings(_env_file=None, **base)


def test_not_configured_raises():
    router = ModelRouter(Settings(_env_file=None, environment="test"))
    assert not router.configured
    with pytest.raises(LLMNotConfiguredError):
        router.client_for("strong")


def test_openai_protocol_and_tier_fallback():
    router = ModelRouter(_settings(llm_base_url="https://example.test/v1"))
    assert router.configured
    strong = router.client_for("strong")
    cheap = router.client_for("cheap")
    assert isinstance(strong, OpenAICompatClient)
    assert isinstance(cheap, OpenAICompatClient)
    assert cheap.model == "strong-m"  # 未配置便宜模型时回退到强模型
    assert router.client_for("strong") is strong  # 客户端已缓存


def test_cheap_model_override():
    router = ModelRouter(_settings(llm_cheap_model="cheap-m"))
    assert router.client_for("cheap").model == "cheap-m"
    assert router.client_for("strong").model == "strong-m"


def test_anthropic_protocol():
    router = ModelRouter(_settings(llm_protocol="anthropic", llm_model="claude-opus-5-5"))
    client = router.client_for("strong")
    assert isinstance(client, AnthropicClient)
    assert client.model == "claude-opus-5-5"
