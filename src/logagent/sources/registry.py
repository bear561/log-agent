# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/registry.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 日志源注册表：注册、查找与健康检查
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from logagent.sources.base import LogSource

ServiceSourceRouter = Callable[[str, str], list[str] | None]


class SourceRegistry:
    """保存已配置的日志源，并按名称或服务解析。"""

    def __init__(
        self,
        sources: Iterable[LogSource] = (),
        service_router: ServiceSourceRouter | None = None,
    ) -> None:
        self._sources: dict[str, LogSource] = {}
        self._service_router = service_router
        for source in sources:
            self.register(source)

    def register(self, source: LogSource) -> None:
        if source.name in self._sources:
            raise ValueError(f"日志源 '{source.name}' 已注册")
        self._sources[source.name] = source

    def get(self, name: str) -> LogSource:
        """按名称取日志源，未知名称抛 ValueError 并列出可用项。"""
        try:
            return self._sources[name]
        except KeyError as exc:
            available = ", ".join(sorted(self._sources)) or "<空>"
            raise ValueError(f"未知日志源 '{name}'，可用: {available}") from exc

    def all(self) -> list[LogSource]:
        return list(self._sources.values())

    def names(self) -> list[str]:
        return sorted(self._sources)

    def resolve(
        self, service: str | None = None, *, tenant_id: str | None = None
    ) -> list[LogSource]:
        """按服务解析日志源。

        配置了服务目录路由且服务声明了 log_sources 时，只返回其中已注册的源；
        无目录条目/未声明/未提供租户时保持现状（全部已注册源都是候选）。
        """
        if service and tenant_id and self._service_router is not None:
            declared = self._service_router(tenant_id, service)
            if declared is not None:
                return [
                    self._sources[name]
                    for name in dict.fromkeys(declared)
                    if name in self._sources
                ]
        return self.all()


__all__ = ["ServiceSourceRouter", "SourceRegistry"]
