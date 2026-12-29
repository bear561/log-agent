# -*- coding: utf-8 -*-
"""
@File    : src/logagent/config.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : 基于 pydantic-settings 的运行时配置（LOGAGENT_ 前缀环境变量）
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """运行时配置。所有环境变量均使用 LOGAGENT_ 前缀。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="LOGAGENT_",
        extra="ignore",
    )

    app_name: str = "logagent"
    environment: Literal["dev", "test", "staging", "prod"] = "dev"
    log_level: str = "INFO"

    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_token: str | None = None
    api_graceful_shutdown_seconds: int = 30
    log_json: bool = False

    database_url: str = "postgresql+psycopg://logagent:logagent@localhost:5432/logagent"
    redis_url: str = "redis://localhost:6379/0"

    default_tenant: str = "default"

    # 查询保护限制
    max_query_hours: int = 24
    max_query_limit: int = 500
    request_timeout_seconds: float = 10.0

    # 本地日志源
    file_source_path: str | None = None
    fake_source_enabled: bool = True

    # LLM：不设默认端点，对话/分析需显式配置
    llm_protocol: Literal["openai", "anthropic"] = "openai"
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None  # 强模型：假设与结论生成
    llm_cheap_model: str | None = None  # 便宜模型：规划与归一化
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 1
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"

    # Agent 预算守卫
    agent_max_tool_calls: int = 12
    agent_max_tokens: int = 60_000
    agent_max_wall_seconds: int = 300
    analyst_max_steps: int = 8
    analyst_max_tool_calls: int = 6
    agent_search_limit: int = 50

    # 编排
    checkpointer: Literal["postgres", "memory"] = "postgres"
    run_event_ttl_seconds: int = 3600
    worker_job_timeout_seconds: int = 600
    worker_max_jobs: int = 10
    worker_job_completion_wait_seconds: int = 30

    # 告警闭环
    webhook_secret: str | None = None
    webhook_signature_tolerance_seconds: int = 300
    webhook_max_body_bytes: int = 1_048_576
    alert_dedupe_window_minutes: int = 30
    alert_storm_threshold: int = 20
    alert_max_per_payload: int = 100
    alert_rate_limit_per_minute: int = 600
    alert_rate_limit_burst: int = 100
    notification_channels: list[str] = Field(default_factory=lambda: ["log"])
    notify_webhook_url: str | None = None
    notify_webhook_secret: str | None = None
    notification_timeout_seconds: float = 10.0
    notification_max_attempts: int = 5

    # 定时日志异常扫描
    scan_enabled: bool = False
    scan_interval_seconds: int = 60
    scan_lookback_minutes: int = 5
    scan_rules_path: str | None = None

    # 代码情报
    repo_cache_dir: str = "./data/repos"
    catalog_dir: str = "./catalog"
    code_index_keep_commits: int = 5
    code_index_timeout_seconds: int = 300
    git_timeout_seconds: int = 60
    code_search_max_limit: int = 10
    stacktrace_max_frames: int = 20

    # 向量检索 / RRF 混合检索 / 重排
    embedding_provider: Literal["none", "openai_compatible", "hash"] = "none"
    embedding_base_url: str | None = None
    embedding_api_key: str | None = None
    embedding_model: str = "bge-m3"
    embedding_dimensions: int = 1024
    embedding_timeout_seconds: float = 10.0
    embedding_batch_size: int = 32
    embedding_max_chars: int = 4000
    rerank_base_url: str | None = None
    rerank_api_key: str | None = None
    rerank_model: str | None = None
    rerank_timeout_seconds: float = 10.0
    rerank_max_candidates: int = 20
    code_search_rrf_k: int = 60
    code_search_candidate_limit: int = 50

    # 代码感知 RCA
    critic_max_rounds: int = 1
    human_review_severity: Literal[
        "never", "critical", "high", "warning"
    ] = "critical"

    # IM 机器人
    im_bot_secret: str | None = None
    im_reply_webhook_url: str | None = None
    im_reply_timeout_seconds: float = 10.0

    # 日志源扩展：Loki / ClickHouse（默认关闭）
    loki_base_url: str | None = None
    loki_tenant_id: str | None = None
    loki_token: str | None = None
    loki_timeout_seconds: float = 10.0
    loki_max_range_hours: int = 168
    clickhouse_url: str | None = None
    clickhouse_database: str = "default"
    clickhouse_table: str = "logs"
    clickhouse_user: str | None = None
    clickhouse_password: str | None = None
    clickhouse_timeout_seconds: float = 10.0
    clickhouse_max_range_hours: int = 168

    # ES/OpenSearch 日志源（默认关闭）
    elasticsearch_url: str | None = None
    elasticsearch_index: str = "logs"
    elasticsearch_user: str | None = None
    elasticsearch_password: str | None = None
    elasticsearch_api_key: str | None = None
    elasticsearch_timeout_seconds: float = 10.0
    elasticsearch_max_range_hours: int = 168
    elasticsearch_timestamp_field: str = "@timestamp"
    elasticsearch_service_field: str = "service"
    elasticsearch_level_field: str = "level"
    elasticsearch_message_field: str = "message"

    # 知识检索（Runbook / Case Memory）
    runbook_dir: str = "./runbooks"
    knowledge_top_k: int = 5
    runbook_max_bytes: int = 262_144

    # 可观测性
    otel_enabled: bool = False
    otel_endpoint: str = "http://localhost:4317"

    @property
    def is_prod(self) -> bool:
        """是否运行在生产环境。"""
        return self.environment == "prod"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """返回进程级缓存的配置单例；测试改环境变量后需调用 clear()。"""
    return Settings()
