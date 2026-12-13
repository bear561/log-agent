# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/__init__.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 日志源包入口：根据配置构建默认源注册表
"""

from __future__ import annotations

from logagent.config import Settings
from logagent.sources.base import LogSource
from logagent.sources.fake import FakeSource
from logagent.sources.file import FileSource
from logagent.sources.registry import SourceRegistry


def build_registry(settings: Settings) -> SourceRegistry:
    sources: list[LogSource] = []
    if settings.fake_source_enabled:
        sources.append(FakeSource())
    if settings.file_source_path:
        sources.append(FileSource(settings.file_source_path))
    return SourceRegistry(sources)


__all__ = [
    "FakeSource",
    "FileSource",
    "LogSource",
    "SourceRegistry",
    "build_registry",
]
