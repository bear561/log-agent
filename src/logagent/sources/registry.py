from __future__ import annotations

from collections.abc import Iterable

from logagent.sources.base import LogSource


class SourceRegistry:
    """Holds configured log sources and resolves them by name or service."""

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
        """Resolve sources for a service.

        P3 will consult the service catalog; for now all registered sources
        are candidates.
        """
        return self.all()


__all__ = ["SourceRegistry"]