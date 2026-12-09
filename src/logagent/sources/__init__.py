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