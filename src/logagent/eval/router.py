# -*- coding: utf-8 -*-
"""
@File    : src/logagent/eval/router.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 评测用确定性 EvalRouter：按上下文调用真实工具并动态引用证据（不触网）
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any

from logagent.llm.base import (
    ChatMessage,
    LLMError,
    LLMResponse,
    ToolCall,
    Usage,
)

_PROMPT_NODES = [
    ("规划器", "plan"),
    ("日志取证分析员", "log_analyst"),
    ("代码取证分析员", "code_analyst"),
    ("结论综合器", "synthesize"),
    ("根因假设审查员", "critic"),
    ("根因分析员", "hypotheses"),
]
_EVIDENCE_RE = re.compile(r"\[(ev-\d+)\] kind=(\w+)")
_WORD_RE = re.compile(r"[a-z0-9_]+")


class EvalRouter:
    """确定性评测路由器：从上下文/证据目录生成合法响应，验证图与门禁机制。"""

    def __init__(
        self,
        now: Any,
        *,
        fail_nodes: set[str] | None = None,
        outage: bool = False,
    ) -> None:
        self.now = now
        self.fail_nodes = set(fail_nodes or ())
        self.outage = outage
        self.calls: list[str] = []

    @staticmethod
    def classify(system: str) -> str:
        """根据 system 提示词中的角色关键词识别当前节点名。"""
        for needle, node in _PROMPT_NODES:
            if needle in system:
                return node
        raise AssertionError(f"unknown prompt in eval router: {system[:80]}")

    @staticmethod
    def _parse_context(text: str) -> dict[str, Any]:
        """从用户消息中提取 JSON 上下文（兼容「排查上下文」前缀与证据目录后缀）。"""
        if text.startswith("排查上下文:\n"):
            rest = text[len("排查上下文:\n") :]
            marker = "\n\n证据目录:\n"
            if marker in rest:
                rest = rest.split(marker, 1)[0]
            try:
                payload = json.loads(rest)
            except json.JSONDecodeError:
                return {}
            return payload if isinstance(payload, dict) else {}
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _alert_context(context: dict[str, Any]) -> dict[str, Any]:
        """取上下文中 dict 形式的 alert，缺失或类型不对返回空字典。"""
        alert = context.get("alert")
        return alert if isinstance(alert, dict) else {}

    def _service(self, context: dict[str, Any]) -> str:
        """取上下文中的服务名，缺省回退 payment-api。"""
        alert = self._alert_context(context)
        return str(
            context.get("service")
            or alert.get("service")
            or "payment-api"
        )

    def _keywords(self, context: dict[str, Any]) -> list[str]:
        """从告警 summary 中提取最多 4 个长度大于 2 的英文关键词。"""
        alert = self._alert_context(context)
        annotations = alert.get("annotations")
        summary = ""
        if isinstance(annotations, dict):
            summary = str(annotations.get("summary", ""))
        words: list[str] = []
        for word in _WORD_RE.findall(summary.lower()):
            if len(word) > 2 and word not in words:
                words.append(word)
            if len(words) >= 4:
                break
        return words

    @staticmethod
    def _tool_turn(messages: list[ChatMessage]) -> bool:
        """消息历史里是否已包含工具返回（即已完成一轮工具调用）。"""
        return any(message.role == "tool" for message in messages)

    def _plan_response(self, context: dict[str, Any]) -> LLMResponse:
        """生成合法 InvestigationPlan JSON（最近 2 小时、目标服务与关键词）。"""
        payload = {
            "objective": "eval 排查",
            "start": (self.now - timedelta(hours=2)).isoformat(),
            "end": self.now.isoformat(),
            "services": [self._service(context)],
            "keywords": self._keywords(context),
            "notes": "eval oracle",
        }
        return LLMResponse(
            text=json.dumps(payload, ensure_ascii=False),
            usage=Usage(tokens_in=20, tokens_out=10),
        )

    def _tool_call(
        self, call_id: str, name: str, arguments: dict[str, Any]
    ) -> LLMResponse:
        """构造带单个工具调用的确定性响应。"""
        return LLMResponse(
            tool_calls=[
                ToolCall(id=call_id, name=name, arguments=arguments)
            ],
            usage=Usage(tokens_in=20, tokens_out=10),
        )

    def _log_response(
        self, messages: list[ChatMessage], context: dict[str, Any]
    ) -> LLMResponse:
        """首轮调用 log_search，已有工具结果后返回完成文本。"""
        if self._tool_turn(messages):
            return LLMResponse(
                text="日志取证完成。", usage=Usage(tokens_in=20, tokens_out=10)
            )
        return self._tool_call(
            "eval-log-1",
            "log_search",
            {
                "services": [self._service(context)],
                "levels": ["error"],
                "start": (self.now - timedelta(hours=2)).isoformat(),
                "end": self.now.isoformat(),
                "limit": 10,
            },
        )

    def _code_response(
        self, messages: list[ChatMessage], context: dict[str, Any]
    ) -> LLMResponse:
        """有堆栈时调 resolve_stacktrace，否则调 code_search，已有结果后收尾。"""
        if self._tool_turn(messages):
            return LLMResponse(
                text="代码取证完成。", usage=Usage(tokens_in=20, tokens_out=10)
            )
        alert = self._alert_context(context)
        annotations = alert.get("annotations")
        stacktrace = ""
        if isinstance(annotations, dict):
            stacktrace = str(annotations.get("stacktrace", ""))
        service = self._service(context)
        if stacktrace.strip():
            return self._tool_call(
                "eval-code-1",
                "resolve_stacktrace",
                {"stacktrace": stacktrace, "service": service},
            )
        keywords = self._keywords(context)
        query = " ".join(keywords) if keywords else "error"
        return self._tool_call(
            "eval-code-1", "code_search", {"query": query}
        )

    def _hypotheses_response(self, messages: list[ChatMessage]) -> LLMResponse:
        """解析证据目录并生成引用前若干条 log/code 证据的根因草稿。"""
        user = messages[-1].content if messages else ""
        grouped: dict[str, list[str]] = {}
        for evidence_id, kind in _EVIDENCE_RE.findall(user):
            grouped.setdefault(kind, []).append(evidence_id)
        log_ids = grouped.get("log", [])
        code_ids = grouped.get("code", [])
        cited = [*log_ids[:1], *code_ids[:1]]
        missing: list[str] = []
        if not log_ids:
            missing.append("log")
        if not code_ids:
            missing.append("code")
        if log_ids and code_ids:
            confidence = "high"
        elif cited:
            confidence = "medium"
        else:
            confidence = "low"
        hypotheses = []
        if cited:
            refs = " ".join(f"[{evidence_id}]" for evidence_id in cited)
            hypotheses.append(
                {
                    "id": "h1",
                    "title": "eval oracle 根因假设",
                    "mechanism": f"依据证据 {refs} 定位到异常路径。",
                    "category": "code_defect" if code_ids else "unknown",
                    "evidence_ids": cited,
                    "confidence": confidence,
                    "verification": [],
                }
            )
            summary = f"综合证据指向异常路径 {refs}。"
        else:
            summary = "证据不足，无法形成假设。"
        payload = {
            "summary": summary,
            "hypotheses": hypotheses,
            "impact": "待人工确认",
            "suggested_actions": ["检查相关代码与最近变更"],
            "confidence": confidence,
            "missing_evidence": missing,
        }
        return LLMResponse(
            text=json.dumps(payload, ensure_ascii=False),
            usage=Usage(tokens_in=30, tokens_out=20),
        )

    def _critic_response(self, messages: list[ChatMessage]) -> LLMResponse:
        """对所有待审查假设返回 supported，且不要求补充证据。"""
        user = messages[-1].content if messages else ""
        marker = "待审查假设:\n"
        hypotheses: list[dict[str, Any]] = []
        if marker in user:
            try:
                parsed = json.loads(user.split(marker, 1)[1])
                if isinstance(parsed, list):
                    hypotheses = [
                        item for item in parsed if isinstance(item, dict)
                    ]
            except json.JSONDecodeError:
                hypotheses = []
        critiques: list[dict[str, Any]] = [
            {
                "hypothesis_id": str(item.get("id", "")),
                "verdict": "supported",
                "issues": [],
                "needs_more_evidence": False,
                "suggested_query": None,
            }
            for item in hypotheses
            if item.get("id")
        ]
        payload = {
            "critiques": critiques,
            "needs_more_evidence": False,
            "focus": [],
        }
        return LLMResponse(
            text=json.dumps(payload, ensure_ascii=False),
            usage=Usage(tokens_in=30, tokens_out=20),
        )

    async def complete(
        self,
        tier: str,
        messages: list[ChatMessage] | tuple[ChatMessage, ...],
        *,
        tools: Any = None,
        max_tokens: int = 16000,
        json_mode: bool = False,
    ) -> LLMResponse:
        """按节点类型返回确定性响应；可按配置注入故障或整站不可用。"""
        del tier, tools, max_tokens, json_mode
        message_list = list(messages)
        node = self.classify(message_list[0].content if message_list else "")
        self.calls.append(node)
        if self.outage:
            raise LLMError("injected llm outage", transient=False)
        if node in self.fail_nodes:
            raise LLMError(f"injected failure at {node}", transient=False)
        context = self._parse_context(
            message_list[1].content if len(message_list) > 1 else ""
        )
        if node == "plan":
            return self._plan_response(context)
        if node == "log_analyst":
            return self._log_response(message_list, context)
        if node == "code_analyst":
            return self._code_response(message_list, context)
        if node == "hypotheses":
            return self._hypotheses_response(message_list)
        if node == "critic":
            return self._critic_response(message_list)
        return LLMResponse(text="{}", usage=Usage())

    def model_for(self, tier: str) -> str:
        """评测模型路由：固定返回 eval-oracle 模型名。"""
        del tier
        return "eval-oracle"

    async def aclose(self) -> None:
        """无外部连接需要关闭。"""
        return None


__all__ = ["EvalRouter"]
