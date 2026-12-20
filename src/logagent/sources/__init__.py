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
from logagent.sources.clickhouse import ClickHouseSource
from logagent.sources.elasticsearch import ElasticsearchSource
from logagent.sources.fake import FakeSource
from logagent.sources.file import FileSource
from logagent.sources.loki import LokiSource
from logagent.sources.registry import ServiceSourceRouter, SourceRegistry


def build_registry(
    settings: Settings, service_router: ServiceSourceRouter | None = None
) -> SourceRegistry:
    sources: list[LogSource] = []
    if settings.fake_source_enabled:
        sources.append(FakeSource())
    if settings.file_source_path:
        sources.append(FileSource(settings.file_source_path))
    if settings.loki_base_url:
        sources.append(
            LokiSource(
                settings.loki_base_url,
                tenant_id=settings.loki_tenant_id,
                token=settings.loki_token,
                timeout=settings.loki_timeout_seconds,
                max_range_hours=settings.loki_max_range_hours,
            )
        )
    if settings.clickhouse_url:
        sources.append(
            ClickHouseSource(
                settings.clickhouse_url,
                database=settings.clickhouse_database,
                table=settings.clickhouse_table,
                user=settings.clickhouse_user,
                password=settings.clickhouse_password,
                timeout=settings.clickhouse_timeout_seconds,
                max_range_hours=settings.clickhouse_max_range_hours,
            )
        )
    if settings.elasticsearch_url:
        sources.append(
            ElasticsearchSource(
                settings.elasticsearch_url,
                index=settings.elasticsearch_index,
                user=settings.elasticsearch_user,
                password=settings.elasticsearch_password,
                api_key=settings.elasticsearch_api_key,
                timeout=settings.elasticsearch_timeout_seconds,
                max_range_hours=settings.elasticsearch_max_range_hours,
                timestamp_field=settings.elasticsearch_timestamp_field,
                service_field=settings.elasticsearch_service_field,
                level_field=settings.elasticsearch_level_field,
                message_field=settings.elasticsearch_message_field,
            )
        )
    return SourceRegistry(sources, service_router=service_router)


__all__ = [
    "ClickHouseSource",
    "ElasticsearchSource",
    "FakeSource",
    "FileSource",
    "LogSource",
    "LokiSource",
    "ServiceSourceRouter",
    "SourceRegistry",
    "build_registry",
]
