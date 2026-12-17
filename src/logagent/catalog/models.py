# -*- coding: utf-8 -*-
"""
@File    : src/logagent/catalog/models.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 服务目录领域模型：服务条目、仓库映射与部署记录
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from logagent.utils.time import ensure_utc

SERVICE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
ENV_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
COMMIT_PATTERN = re.compile(r"^[0-9a-fA-F]{7,40}$")
CREDENTIAL_ENV_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_ALLOWED_URL_PREFIXES = ("https://", "http://", "ssh://", "git@")


class RepoEntry(BaseModel):
    """服务目录中的仓库映射条目。"""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["generic", "github", "gitlab"]
    project: str = Field(min_length=1, max_length=255)
    path_prefix: str = ""
    language: str | None = None
    url: str | None = None
    credential_env: str | None = None

    @field_validator("project")
    @classmethod
    def _strip_project(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("project 不能为空")
        return stripped

    @field_validator("credential_env")
    @classmethod
    def _validate_credential_env(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not CREDENTIAL_ENV_PATTERN.match(value):
            raise ValueError("credential_env 必须是环境变量名（大写字母、数字、下划线）")
        return value

    @model_validator(mode="after")
    def _validate_url(self) -> RepoEntry:
        # 构造期即可解析 URL，确保目录加载阶段就拒绝非法条目
        self.resolved_url()
        return self

    def resolved_url(self) -> str:
        if self.url and self.url.strip():
            candidate = self.url.strip()
            if not candidate.startswith(_ALLOWED_URL_PREFIXES):
                raise ValueError(f"url 协议不受支持: {candidate}")
            return candidate
        if self.provider == "github":
            return f"https://github.com/{self.project}.git"
        if self.provider == "gitlab":
            return f"https://gitlab.com/{self.project}.git"
        raise ValueError("generic provider requires url")


class DeployEntry(BaseModel):
    """某个环境当前部署的 commit。"""

    model_config = ConfigDict(extra="forbid")

    commit: str = Field(pattern=r"^[0-9a-fA-F]{7,40}$")
    deployed_at: datetime | None = None
    by: str | None = Field(default=None, max_length=128)

    @field_validator("deployed_at")
    @classmethod
    def _validate_deployed_at(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class ServiceEntry(BaseModel):
    """服务目录 YAML 的单条服务记录。"""

    model_config = ConfigDict(extra="forbid")

    service: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,127}$")
    team: str | None = None
    repos: list[RepoEntry] = Field(default_factory=list)
    log_sources: list[str] = Field(default_factory=list)
    deploys: dict[str, DeployEntry] = Field(default_factory=dict)
    runbook: str | None = None
    owners: list[str] = Field(default_factory=list)

    @field_validator("deploys")
    @classmethod
    def _validate_env_keys(
        cls, value: dict[str, DeployEntry]
    ) -> dict[str, DeployEntry]:
        for env in value:
            if not ENV_NAME_PATTERN.match(env):
                raise ValueError(f"非法部署环境名 '{env}'")
        return value


__all__ = [
    "COMMIT_PATTERN",
    "CREDENTIAL_ENV_PATTERN",
    "DeployEntry",
    "ENV_NAME_PATTERN",
    "RepoEntry",
    "SERVICE_NAME_PATTERN",
    "ServiceEntry",
]
