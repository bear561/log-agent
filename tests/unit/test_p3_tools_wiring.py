# -*- coding: utf-8 -*-
"""
@File    : tests/unit/test_p3_tools_wiring.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : P3a 工具装配测试：8 个代码工具齐全且聊天图工具集保持仅日志工具
"""

from __future__ import annotations

from logagent.config import Settings
from logagent.graph.deps import GraphDeps
from logagent.sources.registry import SourceRegistry
from logagent.tools.code_tools import build_code_tools

EXPECTED_CODE_TOOLS = {
    "resolve_stacktrace",
    "code_search",
    "symbol_lookup",
    "read_code",
    "recent_changes",
    "blame",
    "owners",
    "related_tests",
}


def test_all_code_tools_registered():
    tools = build_code_tools()
    assert {tool.spec.name for tool in tools} == EXPECTED_CODE_TOOLS


def test_graph_deps_tool_registry_has_only_log_tools():
    settings = Settings(_env_file=None)
    deps = GraphDeps(
        router=None,  # type: ignore[arg-type]
        sources=SourceRegistry(),
        settings=settings,
    )
    graph_tools = {spec.name for spec in deps.tool_registry().specs()}
    assert graph_tools == {
        "list_log_sources",
        "log_search",
        "log_aggregate",
        "log_fields",
    }
    assert graph_tools.isdisjoint(EXPECTED_CODE_TOOLS)
