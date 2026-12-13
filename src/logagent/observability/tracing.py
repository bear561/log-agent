# -*- coding: utf-8 -*-
"""
@File    : src/logagent/observability/tracing.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : OpenTelemetry 链路追踪初始化
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from logagent.config import Settings, get_settings

if TYPE_CHECKING:
    from fastapi import FastAPI

log = structlog.get_logger(__name__)


def setup_tracing(app: FastAPI | None = None) -> None:
    """启用时初始化 OTLP 链路追踪；未启用则不做任何事。"""
    settings: Settings = get_settings()
    if not settings.otel_enabled:
        return

    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(
            resource=Resource.create(
                {
                    "service.name": settings.app_name,
                    "deployment.environment": settings.environment,
                }
            )
        )
        provider.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=settings.otel_endpoint, insecure=True)
            )
        )
        trace.set_tracer_provider(provider)

        if app is not None:
            FastAPIInstrumentor.instrument_app(app)
    except Exception as exc:  # 追踪初始化失败绝不能影响服务
        log.warning("otel_setup_failed", error=str(exc))
