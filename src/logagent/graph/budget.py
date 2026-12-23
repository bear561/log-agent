# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/budget.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 调查预算控制：token、工具调用次数与墙钟时间上限
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from logagent.config import Settings
from logagent.llm.base import Usage
from logagent.utils.time import utcnow


class BudgetState(BaseModel):
    """单次运行的守卫：token、工具调用次数和墙钟时间。任一上限触发即结束取证。"""

    max_tool_calls: int = 12
    max_tokens: int = 60_000
    max_wall_seconds: int = 300
    tokens_in: int = 0
    tokens_out: int = 0
    tool_calls_used: int = 0
    started_at: datetime = Field(default_factory=utcnow)
    degraded_flags: list[str] = Field(default_factory=list)

    @property
    def tokens_used(self) -> int:
        """已消耗的总 token 数（输入 + 输出）。"""
        return self.tokens_in + self.tokens_out

    @classmethod
    def from_settings(cls, settings: Settings) -> BudgetState:
        """从全局配置读取三类预算上限构造初始预算。"""
        return cls(
            max_tool_calls=settings.agent_max_tool_calls,
            max_tokens=settings.agent_max_tokens,
            max_wall_seconds=settings.agent_max_wall_seconds,
        )

    def record_usage(self, usage: Usage) -> None:
        """累加一次模型调用的输入/输出 token。"""
        self.tokens_in += usage.tokens_in
        self.tokens_out += usage.tokens_out

    def record_tool_calls(self, count: int = 1) -> None:
        """累加已执行的工具调用次数。"""
        self.tool_calls_used += count

    def flag(self, name: str) -> None:
        """记录去重后的降级标记，用于报告与指标。"""
        if name not in self.degraded_flags:
            self.degraded_flags.append(name)

    def exhausted(self, now: datetime | None = None) -> str | None:
        """返回预算耗尽的原因；未耗尽则返回 None。"""
        if self.tokens_used >= self.max_tokens:
            return "token_budget"
        if self.tool_calls_used >= self.max_tool_calls:
            return "tool_call_budget"
        current = now or utcnow()
        if (current - self.started_at).total_seconds() >= self.max_wall_seconds:
            return "wall_time_budget"
        return None


__all__ = ["BudgetState"]
