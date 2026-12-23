# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/repos.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : 仓库 API：注册/列出仓库、触发索引与查询索引状态
"""

from __future__ import annotations

import re
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from logagent.api.deps import require_api_token, tenant_id
from logagent.api.queue import enqueue_job
from logagent.catalog.models import RepoEntry
from logagent.observability.audit import record_audit
from logagent.repos.indexer.pipeline import index_job_id
from logagent.storage.db import get_db
from logagent.storage.models import Repo, RepoCommit
from logagent.utils.time import ensure_utc

logger = structlog.get_logger(__name__)

_COMMIT_HEX_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

router = APIRouter(
    prefix="/v1/repos",
    tags=["repos"],
    dependencies=[Depends(require_api_token)],
)


class RepoRegisterRequest(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,254}$")
    provider: Literal["generic", "github", "gitlab"]
    url: str | None = None
    credential_env: str | None = Field(
        default=None, pattern=r"^[A-Z_][A-Z0-9_]*$"
    )
    path_prefix: str = ""
    default_language: str | None = None


class IndexRequest(BaseModel):
    commit: str = Field(pattern=r"^[0-9a-fA-F]{7,40}$")


async def actor_name(x_actor: str | None = Header(default=None)) -> str:
    """从 X-Actor 请求头读取操作人，缺省记为 api。"""
    return x_actor or "api"


def _client_ip(request: Request) -> str | None:
    """取客户端 IP 供审计记录使用。"""
    return request.client.host if request.client else None


def _serialize_repo(row: Repo) -> dict[str, Any]:
    """序列化仓库基础信息。"""
    return {
        "id": row.id,
        "name": row.name,
        "provider": row.provider,
        "url": row.url,
        "credential_env": row.credential_env,
        "path_prefix": row.path_prefix,
        "default_language": row.default_language,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _updated_key(row: RepoCommit) -> tuple[int, float, str]:
    """索引记录排序键：有更新时间的优先，再按时间与 commit。"""
    if row.updated_at is None:
        return (0, 0.0, row.commit)
    return (1, ensure_utc(row.updated_at).timestamp(), row.commit)


@router.get("")
def list_repos(
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """列出当前租户注册的全部仓库。"""
    rows = (
        db.query(Repo)
        .filter(Repo.tenant_id == tenant)
        .order_by(Repo.name)
        .all()
    )
    return {"repos": [_serialize_repo(row) for row in rows]}


@router.post("", status_code=201)
def register_repo(
    payload: RepoRegisterRequest,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """注册仓库：解析访问 URL、按 (provider, name) 查重并记录审计。"""
    try:
        repo_entry = RepoEntry(
            provider=payload.provider,
            project=payload.name,
            path_prefix=payload.path_prefix,
            language=payload.default_language,
            url=payload.url,
            credential_env=payload.credential_env,
        )
        resolved_url = repo_entry.resolved_url()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail=f"invalid repo: {exc}"
        ) from exc

    existing = (
        db.query(Repo)
        .filter(
            Repo.tenant_id == tenant,
            Repo.provider == payload.provider,
            Repo.name == payload.name,
        )
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status_code=409, detail="repo already exists"
        )
    row = Repo(
        tenant_id=tenant,
        name=payload.name,
        provider=payload.provider,
        url=resolved_url,
        credential_env=payload.credential_env,
        path_prefix=payload.path_prefix,
        default_language=payload.default_language,
    )
    db.add(row)
    db.flush()
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="repo.registered",
        resource_type="repo",
        resource_id=row.id,
        detail={
            "name": payload.name,
            "provider": payload.provider,
            "url": resolved_url,
            "credential_env": payload.credential_env,
            "path_prefix": payload.path_prefix,
            "default_language": payload.default_language,
        },
        ip=_client_ip(request),
    )
    db.commit()
    return _serialize_repo(row)


@router.post("/{repo_id}/index", status_code=202)
async def request_index(
    repo_id: str,
    payload: IndexRequest,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """登记待索引 commit 并投递后台索引任务；支持短 SHA 前缀匹配已有记录。"""
    repo = (
        db.query(Repo)
        .filter(Repo.id == repo_id, Repo.tenant_id == tenant)
        .first()
    )
    if repo is None:
        raise HTTPException(status_code=404, detail="repo not found")

    commit = payload.commit.lower()
    rows = (
        db.query(RepoCommit)
        .filter(
            RepoCommit.tenant_id == tenant,
            RepoCommit.repo_id == repo_id,
        )
        .all()
    )
    row = next((item for item in rows if item.commit == commit), None)
    if row is None:
        prefix_matches = [
            item
            for item in rows
            if item.commit.lower().startswith(commit)
            or commit.startswith(item.commit.lower())
        ]
        if prefix_matches:
            prefix_matches.sort(
                key=lambda item: len(item.commit), reverse=True
            )
            row = prefix_matches[0]
    if row is None:
        row = RepoCommit(
            tenant_id=tenant,
            repo_id=repo_id,
            commit=commit,
            status="pending",
        )
        db.add(row)
    else:
        if len(commit) > len(row.commit) and commit.startswith(
            row.commit.lower()
        ):
            row.commit = commit
        row.status = "pending"
        row.error = None
        row.symbol_count = 0
        row.chunk_count = 0
        row.embedded_count = 0
        row.truncated_files = 0
        row.indexed_at = None
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="repo.index_requested",
        resource_type="repo",
        resource_id=repo_id,
        detail={"repo_id": repo_id, "commit": commit},
        ip=_client_ip(request),
    )
    db.commit()

    queued = True
    try:
        await enqueue_job(
            "index_repo_commit",
            tenant,
            repo_id,
            commit,
            job_id=index_job_id(repo_id, commit),
        )
    except Exception as exc:
        queued = False
        logger.warning(
            "repo.index_enqueue_failed",
            repo_id=repo_id,
            error_type=type(exc).__name__,
        )
    return {
        "repo_id": repo_id,
        "commit": commit,
        "status": "pending",
        "queued": queued,
    }


@router.get("/{repo_id}/index/{commit}")
def get_index_status(
    repo_id: str,
    commit: str,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """查询指定仓库某 commit 的索引状态，短 SHA 取最新匹配记录。"""
    repo = (
        db.query(Repo)
        .filter(Repo.id == repo_id, Repo.tenant_id == tenant)
        .first()
    )
    if repo is None:
        raise HTTPException(status_code=404, detail="repo not found")
    if not _COMMIT_HEX_RE.match(commit):
        raise HTTPException(
            status_code=404, detail="index record not found"
        )
    target = commit.lower()
    rows = (
        db.query(RepoCommit)
        .filter(
            RepoCommit.tenant_id == tenant,
            RepoCommit.repo_id == repo_id,
        )
        .all()
    )
    matches = [
        item
        for item in rows
        if item.commit.lower() == target
        or item.commit.lower().startswith(target)
        or target.startswith(item.commit.lower())
    ]
    if not matches:
        raise HTTPException(
            status_code=404, detail="index record not found"
        )
    row = max(matches, key=_updated_key)
    return {
        "repo_id": repo_id,
        "commit": row.commit,
        "status": row.status,
        "error": row.error,
        "symbol_count": row.symbol_count,
        "chunk_count": row.chunk_count,
        "embedded_count": row.embedded_count,
        "truncated_files": row.truncated_files,
        "indexed_at": row.indexed_at,
    }


__all__ = [
    "IndexRequest",
    "RepoRegisterRequest",
    "actor_name",
    "router",
]
