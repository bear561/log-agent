# -*- coding: utf-8 -*-
"""
@File    : src/logagent/observability/metrics.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : Prometheus 指标定义与 ASGI 暴露端点
"""

from __future__ import annotations

from prometheus_client import Counter, Histogram, make_asgi_app

HTTP_REQUESTS = Counter(
    "logagent_http_requests_total",
    "HTTP requests handled by the API",
    ["method", "path", "status"],
)
HTTP_LATENCY = Histogram(
    "logagent_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
LOG_SOURCE_QUERIES = Counter(
    "logagent_log_source_queries_total",
    "Queries issued to log sources",
    ["source", "operation", "status"],
)
ANALYSIS_RUNS = Counter(
    "logagent_analysis_runs_total",
    "Agent analysis runs",
    ["kind", "status"],
)
BUDGET_EXCEEDED = Counter(
    "logagent_budget_exceeded_total",
    "Analysis runs that hit a budget limit",
    ["tenant_id"],
)
ALERT_INGESTION = Counter(
    "logagent_alerts_total",
    "Inbound alerts by provider and ingest decision",
    ["provider", "decision"],
)
NOTIFICATION_DELIVERIES = Counter(
    "logagent_notification_deliveries_total",
    "Notification delivery attempts by channel and final status",
    ["channel", "status"],
)


def prometheus_asgi_app():
    return make_asgi_app()


__all__ = [
    "ALERT_INGESTION",
    "ANALYSIS_RUNS",
    "BUDGET_EXCEEDED",
    "HTTP_LATENCY",
    "HTTP_REQUESTS",
    "LOG_SOURCE_QUERIES",
    "NOTIFICATION_DELIVERIES",
    "prometheus_asgi_app",
]
