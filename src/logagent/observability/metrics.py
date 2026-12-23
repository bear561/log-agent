# -*- coding: utf-8 -*-
"""
@File    : src/logagent/observability/metrics.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : Prometheus 指标定义与 ASGI 暴露端点
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram, make_asgi_app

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
CODE_INDEX_JOBS = Counter(
    "logagent_code_index_jobs_total",
    "Repo commit indexing jobs",
    ["status"],
)
CODE_INDEX_DURATION = Histogram(
    "logagent_code_index_duration_seconds",
    "Repo commit indexing duration",
    buckets=(0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300),
)
CODE_INDEX_LAST_READY_TIMESTAMP = Gauge(
    "logagent_code_index_last_ready_timestamp_seconds",
    "Unix timestamp of the latest ready commit per repo (freshness = time() - metric)",
    ["repo_id"],
)
CODE_SEARCH_LATENCY = Histogram(
    "logagent_code_search_latency_seconds",
    "Code search latency",
    ["backend"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5),
)
STACKTRACE_PARSES = Counter(
    "logagent_stacktrace_parse_total",
    "Stacktrace parse attempts",
    ["language", "result"],
)
CODE_EMBEDDING_JOBS = Counter(
    "logagent_code_embedding_jobs_total",
    "Code embedding generation jobs",
    ["status"],
)
CODE_EMBEDDING_DURATION = Histogram(
    "logagent_code_embedding_duration_seconds",
    "Code embedding generation duration",
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
CODE_RERANK_REQUESTS = Counter(
    "logagent_code_rerank_requests_total",
    "Code rerank requests",
    ["status"],
)
CODE_SEARCH_FALLBACK = Counter(
    "logagent_code_search_fallbacks_total",
    "Code search degraded fallbacks",
    ["reason"],
)
FEEDBACK_RATINGS = Counter(
    "logagent_feedback_total",
    "Engineer feedback ratings on incident reports",
    ["rating"],
)
INCIDENT_RESOLUTIONS = Histogram(
    "logagent_incident_resolution_seconds",
    "Seconds from incident creation to close",
    buckets=(60, 300, 900, 1800, 3600, 7200, 14400, 28800, 86400),
)
INCIDENT_REOPENS = Counter(
    "logagent_incident_reopens_total",
    "Incident reopen actions",
)
INCIDENT_REANALYSIS = Counter(
    "logagent_incident_reanalysis_total",
    "Incident analysis triggers",
    ["trigger"],
)
LLM_REQUESTS = Counter(
    "logagent_llm_requests_total",
    "LLM API requests by tier and outcome",
    ["tier", "outcome"],
)
LLM_TOKENS = Counter(
    "logagent_llm_tokens_total",
    "LLM tokens by tier and direction",
    ["tier", "direction"],
)


def prometheus_asgi_app():
    """创建暴露 Prometheus 指标的 ASGI 应用（挂载到 /metrics）。"""
    return make_asgi_app()


__all__ = [
    "ALERT_INGESTION",
    "ANALYSIS_RUNS",
    "BUDGET_EXCEEDED",
    "CODE_EMBEDDING_DURATION",
    "CODE_EMBEDDING_JOBS",
    "CODE_INDEX_DURATION",
    "CODE_INDEX_JOBS",
    "CODE_INDEX_LAST_READY_TIMESTAMP",
    "CODE_RERANK_REQUESTS",
    "CODE_SEARCH_FALLBACK",
    "CODE_SEARCH_LATENCY",
    "FEEDBACK_RATINGS",
    "HTTP_LATENCY",
    "HTTP_REQUESTS",
    "INCIDENT_REANALYSIS",
    "INCIDENT_REOPENS",
    "INCIDENT_RESOLUTIONS",
    "LLM_REQUESTS",
    "LLM_TOKENS",
    "LOG_SOURCE_QUERIES",
    "NOTIFICATION_DELIVERIES",
    "STACKTRACE_PARSES",
    "prometheus_asgi_app",
]
