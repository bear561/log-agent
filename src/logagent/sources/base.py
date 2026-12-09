from __future__ import annotations

from abc import ABC, abstractmethod

from logagent.models.log import Bucket, FieldInfo, LogEvent, LogQuery, SourceCapabilities


class LogSource(ABC):
    """Contract every log backend adapter must implement.

    Adapters declare capabilities and translate the internal query DSL into
    their native query language. They must never accept raw native queries.
    """

    name: str

    @abstractmethod
    def capabilities(self) -> SourceCapabilities:
        raise NotImplementedError

    @abstractmethod
    async def search(self, query: LogQuery) -> list[LogEvent]:
        raise NotImplementedError

    async def aggregate(
        self, query: LogQuery, group_by: list[str]
    ) -> list[Bucket]:
        raise NotImplementedError(f"日志源 '{self.name}' 不支持聚合查询")

    async def fields(self, service: str | None = None) -> list[FieldInfo]:
        return []

    async def health(self) -> bool:
        return True