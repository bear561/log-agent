# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/base.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 日志后端适配器契约（LogSource 抽象基类）
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from logagent.models.log import Bucket, FieldInfo, LogEvent, LogQuery, SourceCapabilities


class LogSource(ABC):
    """所有日志后端适配器需实现的契约。

    适配器声明自身能力，并把内部查询 DSL 翻译为原生查询语言；
    绝不接受原始原生查询语句。
    """

    name: str

    @abstractmethod
    def capabilities(self) -> SourceCapabilities:
        """声明该日志源支持的查询能力与时间窗上限。"""
        raise NotImplementedError

    @abstractmethod
    async def search(self, query: LogQuery) -> list[LogEvent]:
        """按内部查询 DSL 检索日志事件。"""
        raise NotImplementedError

    async def aggregate(
        self, query: LogQuery, group_by: list[str]
    ) -> list[Bucket]:
        """按字段分组计数；默认实现表示不支持聚合。"""
        raise NotImplementedError(f"日志源 '{self.name}' 不支持聚合查询")

    async def fields(self, service: str | None = None) -> list[FieldInfo]:
        """返回该源可查询的字段 schema；默认不支持时为空列表。"""
        return []

    async def health(self) -> bool:
        """健康检查；默认视为可用。"""
        return True
