from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. All env vars use the LOGAGENT_ prefix."""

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

    database_url: str = "postgresql+psycopg://logagent:logagent@localhost:5432/logagent"
    redis_url: str = "redis://localhost:6379/0"

    default_tenant: str = "default"

    # Query guardrails
    max_query_hours: int = 24
    max_query_limit: int = 500
    request_timeout_seconds: float = 10.0

    # Local sources
    file_source_path: str | None = None
    fake_source_enabled: bool = True

    # Observability
    otel_enabled: bool = False
    otel_endpoint: str = "http://localhost:4317"

    @property
    def is_prod(self) -> bool:
        return self.environment == "prod"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()