# -*- coding: utf-8 -*-
"""
@File    : src/logagent/models/code.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 代码情报领域模型：仓库能力、提交/差异/责备、堆栈帧与检索结果
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from logagent.utils.time import ensure_utc

RepoProvider = Literal["generic", "github", "gitlab"]


class RepoCapabilities(BaseModel):
    """仓库连接器能力声明。"""

    fetch: bool = True
    read: bool = True
    blame: bool = True
    log: bool = True
    diff: bool = True
    grep: bool = True
    hosted_meta: bool = False


class RepoRef(BaseModel):
    """连接器操作所需的仓库引用。"""

    id: str
    tenant_id: str
    name: str
    provider: RepoProvider
    url: str
    credential_env: str | None = None
    path_prefix: str = ""
    default_language: str | None = None


class FileEntry(BaseModel):
    path: str
    size: int | None = None


class GrepMatch(BaseModel):
    path: str
    line: int
    text: str


class PullRequestRef(BaseModel):
    number: int
    title: str
    url: str
    author: str | None = None
    merged_at: datetime | None = None

    @field_validator("merged_at")
    @classmethod
    def _validate_merged_at(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class HostedMeta(BaseModel):
    provider: RepoProvider
    commit: str
    pull_requests: list[PullRequestRef] = Field(default_factory=list)


class CommitInfo(BaseModel):
    sha: str
    author: str
    authored_at: datetime
    message: str
    parents: list[str] = Field(default_factory=list)
    pull_requests: list[PullRequestRef] = Field(default_factory=list)

    @field_validator("authored_at")
    @classmethod
    def _validate_authored_at(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class FileDiff(BaseModel):
    path: str
    old_path: str | None = None
    change_type: Literal["added", "modified", "deleted", "renamed"]
    additions: int = 0
    deletions: int = 0
    patch: str | None = None


class BlameLine(BaseModel):
    line: int
    sha: str
    author: str
    authored_at: datetime
    summary: str
    content: str = ""

    @field_validator("authored_at")
    @classmethod
    def _validate_authored_at(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class StackFrame(BaseModel):
    language: Literal[
        "java", "python", "go", "node", "rust", "csharp", "php", "ruby"
    ]
    path_hint: str | None = None
    symbol_hint: str | None = None
    line: int | None = None
    column: int | None = None
    raw: str


class IndexStatus(StrEnum):
    PENDING = "pending"
    INDEXING = "indexing"
    READY = "ready"
    FAILED = "failed"


class ChunkHit(BaseModel):
    id: str
    repo_id: str
    commit: str
    path: str
    symbol: str | None = None
    language: str
    start_line: int
    end_line: int
    chunk_kind: str
    content: str
    score: float = 0.0


class CodeSearchResult(BaseModel):
    hits: list[ChunkHit] = Field(default_factory=list)
    degraded: bool = False
    reason: str | None = None
    scoped_commits: list[str] = Field(default_factory=list)


class DeployRef(BaseModel):
    service: str
    env: str
    commit: str
    deployed_at: datetime | None = None
    by: str | None = None

    @field_validator("deployed_at")
    @classmethod
    def _validate_deployed_at(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


__all__ = [
    "BlameLine",
    "ChunkHit",
    "CodeSearchResult",
    "CommitInfo",
    "DeployRef",
    "FileDiff",
    "FileEntry",
    "GrepMatch",
    "HostedMeta",
    "IndexStatus",
    "PullRequestRef",
    "RepoCapabilities",
    "RepoProvider",
    "RepoRef",
    "StackFrame",
]
