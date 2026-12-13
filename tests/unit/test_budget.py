# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_budget.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 调查预算测试：token、工具调用与墙钟时间上限
"""

from datetime import timedelta

from logagent.graph.budget import BudgetState
from logagent.llm.base import Usage
from logagent.utils.time import utcnow


def test_token_budget():
    budget = BudgetState(max_tokens=100)
    assert budget.exhausted() is None
    budget.record_usage(Usage(tokens_in=60, tokens_out=50))
    assert budget.tokens_used == 110
    assert budget.exhausted() == "token_budget"


def test_tool_call_budget():
    budget = BudgetState(max_tool_calls=2)
    budget.record_tool_calls(2)
    assert budget.exhausted() == "tool_call_budget"


def test_wall_time_budget():
    budget = BudgetState(max_wall_seconds=60, started_at=utcnow() - timedelta(seconds=120))
    assert budget.exhausted() == "wall_time_budget"


def test_flags_deduplicated():
    budget = BudgetState()
    budget.flag("plan_degraded")
    budget.flag("plan_degraded")
    assert budget.degraded_flags == ["plan_degraded"]
