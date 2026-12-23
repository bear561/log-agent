# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/deps.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 图运行时依赖容器：日志源、LLM 路由与事件发射器
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from logagent.config import Settings
from logagent.llm.router import ModelRouter
from logagent.sources.registry import SourceRegistry
from logagent.tools.base import ToolRegistry
from logagent.tools.code_tools import build_code_tools
from logagent.tools.knowledge_tools import build_knowledge_tools
from logagent.tools.log_tools import build_log_tools
from logagent.utils.time import utcnow

if TYPE_CHECKING:
    from logagent.knowledge.services import KnowledgeServices
    from logagent.repos.services import CodeServices


@dataclass
class GraphDeps:
    """可注入依赖；测试中用假的 router 和日志源替换。"""

    router: ModelRouter
    sources: SourceRegistry
    settings: Settings
    now: Callable[[], datetime] = field(default=utcnow)
    code: CodeServices | None = None
    knowledge: KnowledgeServices | None = None

    def tool_registry(self) -> ToolRegistry:
        """构建单次日志分析运行使用的日志工具注册表。"""
        return ToolRegistry(build_log_tools())

    def code_tool_registry(self) -> ToolRegistry:
        """构建单次代码分析运行使用的代码工具注册表。"""
        return ToolRegistry(build_code_tools())

    def knowledge_tool_registry(self) -> ToolRegistry:
        """构建单次知识分析运行使用的知识工具注册表。"""
        return ToolRegistry(build_knowledge_tools())


__all__ = ["GraphDeps"]
