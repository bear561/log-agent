# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/registry.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 日志源注册表：注册、查找与健康检查
"""

from __future__ import annotations

from collections.abc import Iterable

from logagent.sources.base import LogSource


class SourceRegistry:
    """保存已配置的日志源，并按名称或服务解析。"""

    def __init__(self, sources: Iterable[LogSource] = ()) -> None:
        self._sources: dict[str, LogSource] = {}
        for source in sources:
            self.register(source)

    def register(self, source: LogSource) -> None:
        if source.name in self._sources:
            raise ValueError(f"日志源 '{source.name}' 已注册")
        self._sources[source.name] = source

    def get(self, name: str) -> LogSource:
        try:
            return self._sources[name]
        except KeyError as exc:
            available = ", ".join(sorted(self._sources)) or "<空>"
            raise ValueError(f"未知日志源 '{name}'，可用: {available}") from exc

    def all(self) -> list[LogSource]:
        return list(self._sources.values())

    def names(self) -> list[str]:
        return sorted(self._sources)

    def resolve(self, service: str | None = None) -> list[LogSource]:
        """按服务解析日志源。

        P3 会接入服务目录；目前所有已注册源都是候选。
        """
        return self.all()


__all__ = ["SourceRegistry"]
