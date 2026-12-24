# -*- coding: utf-8 -*-
"""
@File    : src/logagent/tools/base.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 工具抽象：参数模型、执行上下文、结果与注册表
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, ValidationError

from logagent.config import Settings
from logagent.llm.base import ToolSpec
from logagent.models.incident import Evidence
from logagent.sources.registry import SourceRegistry
from logagent.utils.time import utcnow

if TYPE_CHECKING:
    from logagent.knowledge.services import KnowledgeServices
    from logagent.repos.services import CodeServices


class ToolResult(BaseModel):
    ok: bool = True
    content: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    degraded: bool = False
    reason: str | None = None


class ToolContext:
    """所有工具共享的单次运行上下文。"""

    def __init__(
        self,
        *,
        tenant_id: str,
        registry: SourceRegistry,
        settings: Settings,
        now: Callable[[], datetime] = utcnow,
        code: CodeServices | None = None,
        evidence_prefix: str = "ev",
        knowledge: KnowledgeServices | None = None,
        service: str | None = None,
        services: list[str] | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.registry = registry
        self.settings = settings
        self.now = now
        self.code = code
        self.knowledge = knowledge
        self.service = service
        self.services = list(services or [])
        self.evidence_prefix = evidence_prefix or "ev"
        self._evidence_counter = 0

    def new_evidence_id(self) -> str:
        """生成当前运行内递增的证据 ID（如 ev-0001 / code-0001）。"""
        self._evidence_counter += 1
        return f"{self.evidence_prefix}-{self._evidence_counter:04d}"


ArgsModel = type[BaseModel]
Handler = Callable[[Any, ToolContext], Awaitable[ToolResult]]


class Tool:
    """白名单内的只读工具。参数由 Pydantic 模型校验。"""

    def __init__(
        self,
        *,
        name: str,
        description: str,
        handler: Handler,
        args_model: ArgsModel | None = None,
    ) -> None:
        self.args_model = args_model
        self.handler = handler
        parameters: dict[str, Any] = (
            args_model.model_json_schema()
            if args_model is not None
            else {"type": "object", "properties": {}}
        )
        self.spec = ToolSpec(name=name, description=description, parameters=parameters)

    async def execute(self, arguments: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """校验参数并执行工具；校验/执行异常均转为 ok=False 的结果。"""
        if self.args_model is not None:
            try:
                args = self.args_model.model_validate(arguments)
            except ValidationError as exc:
                return ToolResult(ok=False, content=f"工具参数非法: {exc.errors()}")
        else:
            args = None
        try:
            return await self.handler(args, ctx)
        except Exception as exc:  # 工具异常转为数据返回，绝不中断整次运行
            return ToolResult(ok=False, content=f"工具执行失败: {exc}")


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if tool.spec.name in self._tools:
            raise ValueError(f"工具 '{tool.spec.name}' 已注册")
        self._tools[tool.spec.name] = tool

    def specs(self) -> list[ToolSpec]:
        return [tool.spec for tool in self._tools.values()]

    def names(self) -> list[str]:
        return sorted(self._tools)

    async def execute(
        self, name: str, arguments: dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """按名称查找工具并执行；未知工具返回可用工具列表。"""
        tool = self._tools.get(name)
        if tool is None:
            available = ", ".join(self.names())
            return ToolResult(ok=False, content=f"未知工具 '{name}'，可用: {available}")
        return await tool.execute(arguments, ctx)


__all__ = ["Tool", "ToolContext", "ToolRegistry", "ToolResult"]
