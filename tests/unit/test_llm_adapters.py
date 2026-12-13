# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_llm_adapters.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : LLM 适配器测试：使用桩 SDK 客户端，不联网、不消耗真实 token
"""

from types import SimpleNamespace

import pytest

from logagent.llm.anthropic_client import (
    AnthropicClient,
    to_anthropic_messages,
    to_anthropic_tools,
)
from logagent.llm.base import ChatMessage, LLMRefusalError, ToolCall, ToolSpec
from logagent.llm.openai_compat import (
    OpenAICompatClient,
    to_openai_messages,
    to_openai_tools,
)

SPEC = ToolSpec(
    name="log_search",
    description="search logs",
    parameters={"type": "object", "properties": {"keywords": {"type": "array"}}},
)


def test_openai_message_conversion():
    messages = [
        ChatMessage(role="system", content="sys"),
        ChatMessage(role="user", content="q"),
        ChatMessage(
            role="assistant",
            content="thinking",
            tool_calls=[ToolCall(id="c1", name="log_search", arguments={"keywords": ["x"]})],
        ),
        ChatMessage(role="tool", tool_call_id="c1", content="result"),
    ]
    converted = to_openai_messages(messages)
    assert converted[0] == {"role": "system", "content": "sys"}
    assert converted[2]["tool_calls"][0]["function"]["name"] == "log_search"
    assert converted[3] == {"role": "tool", "tool_call_id": "c1", "content": "result"}
    tools = to_openai_tools([SPEC])
    assert tools[0]["type"] == "function"
    assert tools[0]["function"]["parameters"] == SPEC.parameters


def test_anthropic_message_conversion_merges_tool_results():
    messages = [
        ChatMessage(role="system", content="sys-a"),
        ChatMessage(role="system", content="sys-b"),
        ChatMessage(role="user", content="q"),
        ChatMessage(
            role="assistant",
            tool_calls=[
                ToolCall(id="c1", name="t", arguments={"a": 1}),
                ToolCall(id="c2", name="t", arguments={"a": 2}),
            ],
        ),
        ChatMessage(role="tool", tool_call_id="c1", content="r1"),
        ChatMessage(role="tool", tool_call_id="c2", content="r2"),
    ]
    system, converted = to_anthropic_messages(messages)
    assert system == "sys-a\n\nsys-b"
    assert converted[0] == {"role": "user", "content": "q"}
    assert converted[1]["content"][0]["type"] == "tool_use"
    # 并行工具结果必须落在同一条 user 消息中
    assert converted[2]["role"] == "user"
    assert [b["tool_use_id"] for b in converted[2]["content"]] == ["c1", "c2"]
    assert to_anthropic_tools([SPEC])[0]["input_schema"] == SPEC.parameters


def _openai_stub(response=None, error=None):
    async def create(**kwargs):
        if error is not None:
            raise error
        return response

    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        close=_noop,
    )


async def _noop():
    return None


async def test_openai_complete_parses_tool_calls():
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="",
                    tool_calls=[
                        SimpleNamespace(
                            id="c1",
                            function=SimpleNamespace(
                                name="log_search", arguments='{"keywords": ["timeout"]}'
                            ),
                        )
                    ],
                ),
                finish_reason="tool_calls",
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        model="deepseek-chat",
    )
    client = OpenAICompatClient(
        api_key="k", model="deepseek-chat", client=_openai_stub(response)
    )
    result = await client.complete([ChatMessage(role="user", content="q")], tools=[SPEC])
    assert result.tool_calls[0].arguments == {"keywords": ["timeout"]}
    assert result.usage.tokens_in == 10
    assert result.usage.tokens_out == 5
    assert result.stop_reason == "tool_calls"


async def test_openai_invalid_tool_arguments_become_empty_dict():
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="",
                    tool_calls=[
                        SimpleNamespace(
                            id="c1",
                            function=SimpleNamespace(name="t", arguments="{broken"),
                        )
                    ],
                ),
                finish_reason="tool_calls",
            )
        ],
        usage=None,
        model="m",
    )
    client = OpenAICompatClient(api_key="k", model="m", client=_openai_stub(response))
    result = await client.complete([ChatMessage(role="user", content="q")])
    assert result.tool_calls[0].arguments == {}


def _anthropic_response(content, stop_reason="end_turn"):
    return SimpleNamespace(
        content=content,
        stop_reason=stop_reason,
        stop_details=None,
        usage=SimpleNamespace(input_tokens=3, output_tokens=4),
        model="claude-opus-5-5",
    )


async def test_anthropic_complete_text_and_tool_use():
    response = _anthropic_response(
        [
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text="发现错误"),
            SimpleNamespace(type="tool_use", id="c1", name="log_search", input={"a": 1}),
        ],
        stop_reason="tool_use",
    )
    captured = {}

    async def create(**kwargs):
        captured.update(kwargs)
        return response

    stub = SimpleNamespace(
        messages=SimpleNamespace(create=create),
        beta=SimpleNamespace(messages=SimpleNamespace(create=create)),
        close=_noop,
    )
    client = AnthropicClient(api_key="k", model="claude-opus-5-5", client=stub)
    result = await client.complete(
        [ChatMessage(role="system", content="sys"), ChatMessage(role="user", content="q")],
        tools=[SPEC],
    )
    assert result.text == "发现错误"
    assert result.tool_calls[0].arguments == {"a": 1}
    assert result.usage.tokens_in == 3
    # 当前模型：自适应思考 + effort + 服务端拒答回退
    assert captured["thinking"] == {"type": "adaptive"}
    assert captured["output_config"] == {"effort": "medium"}
    assert captured["betas"] == ["server-side-fallback-2026-07-01"]
    assert captured["fallbacks"] == "default"
    assert captured["system"] == "sys"


async def test_anthropic_older_model_plain_path():
    response = _anthropic_response([SimpleNamespace(type="text", text="ok")])
    captured = {}

    async def create(**kwargs):
        captured.update(kwargs)
        return response

    async def beta_create(**kwargs):
        raise AssertionError("旧模型不得走 fallback beta 路径")

    stub = SimpleNamespace(
        messages=SimpleNamespace(create=create),
        beta=SimpleNamespace(messages=SimpleNamespace(create=beta_create)),
        close=_noop,
    )
    client = AnthropicClient(api_key="k", model="claude-3-5-haiku-20241022", client=stub)
    result = await client.complete([ChatMessage(role="user", content="q")])
    assert result.text == "ok"
    assert "thinking" not in captured
    assert "betas" not in captured


async def test_anthropic_refusal_raises():
    response = _anthropic_response([], stop_reason="refusal")

    async def create(**kwargs):
        return response

    stub = SimpleNamespace(
        messages=SimpleNamespace(create=create),
        beta=SimpleNamespace(messages=SimpleNamespace(create=create)),
        close=_noop,
    )
    client = AnthropicClient(api_key="k", model="claude-opus-5-5", client=stub)
    with pytest.raises(LLMRefusalError):
        await client.complete([ChatMessage(role="user", content="q")])
