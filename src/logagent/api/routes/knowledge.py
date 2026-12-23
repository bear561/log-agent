# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/knowledge.py
@Time    : 2026-12-21
@Author  : Xiong Jie
@Desc    : 知识管理 API：租户 Runbook 列表、读取、写入与删除
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from logagent.api.deps import require_api_token, tenant_id
from logagent.config import get_settings
from logagent.knowledge.models import RunbookDocument
from logagent.knowledge.runbooks import RunbookStore, RunbookTooLargeError
from logagent.observability.audit import record_audit
from logagent.storage.db import get_db
from logagent.utils.time import ensure_utc

router = APIRouter(
    prefix="/v1/knowledge",
    tags=["knowledge"],
    dependencies=[Depends(require_api_token)],
)


class RunbookWriteRequest(BaseModel):
    content: str


async def actor_name(x_actor: str | None = Header(default=None)) -> str:
    """从 X-Actor 请求头读取操作人，缺省记为 api。"""
    return x_actor or "api"


def _client_ip(request: Request) -> str | None:
    """取客户端 IP 供审计记录使用。"""
    return request.client.host if request.client else None


def get_runbook_store() -> RunbookStore:
    """FastAPI 依赖：按当前配置创建 RunbookStore。"""
    return RunbookStore(get_settings())


def _serialize_meta(document: RunbookDocument) -> dict[str, Any]:
    """序列化 Runbook 元信息（名称、大小、修改时间）。"""
    return {
        "name": document.name,
        "size_bytes": document.size_bytes,
        "modified_at": ensure_utc(document.modified_at),
    }


@router.get("/runbooks")
def list_runbooks(
    tenant: str = Depends(tenant_id),
    store: RunbookStore = Depends(get_runbook_store),
) -> dict[str, Any]:
    """列出当前租户的全部 Runbook 元信息（不含正文）。"""
    try:
        documents = store.list_documents(tenant)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "tenant": tenant,
        "runbooks": [_serialize_meta(item) for item in documents],
    }


@router.get("/runbooks/{name}")
def get_runbook(
    name: str,
    tenant: str = Depends(tenant_id),
    store: RunbookStore = Depends(get_runbook_store),
) -> dict[str, Any]:
    """读取指定 Runbook 的元信息与完整 Markdown 内容。"""
    try:
        document = store.read_document(tenant, name)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="runbook not found"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = _serialize_meta(document)
    payload["content"] = document.content
    return payload


@router.put("/runbooks/{name}")
def put_runbook(
    name: str,
    body: RunbookWriteRequest,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
    store: RunbookStore = Depends(get_runbook_store),
) -> dict[str, Any]:
    """新建或覆盖 Runbook，校验非空与大小上限后写盘并记审计。"""
    content = body.content
    if not content.strip():
        raise HTTPException(
            status_code=400, detail="runbook content is empty"
        )
    settings = get_settings()
    byte_length = len(content.encode("utf-8"))
    if byte_length > settings.runbook_max_bytes:
        raise HTTPException(
            status_code=413,
            detail="runbook content too large",
        )
    try:
        document, created = store.write_document(
            tenant,
            name,
            content,
            max_bytes=settings.runbook_max_bytes,
        )
    except RunbookTooLargeError as exc:
        raise HTTPException(
            status_code=413, detail="runbook content too large"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail="failed to write runbook"
        ) from exc
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="runbook.created" if created else "runbook.updated",
        resource_type="runbook",
        resource_id=document.name,
        detail={
            "name": document.name,
            "size_bytes": document.size_bytes,
        },
        ip=_client_ip(request),
    )
    db.commit()
    payload = _serialize_meta(document)
    payload["created"] = created
    return payload


@router.delete("/runbooks/{name}")
def delete_runbook(
    name: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    actor: str = Depends(actor_name),
    db: Session = Depends(get_db),
    store: RunbookStore = Depends(get_runbook_store),
) -> dict[str, Any]:
    """删除指定 Runbook，不存在时返回 404，并记录审计。"""
    try:
        store.delete_document(tenant, name)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="runbook not found"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_audit(
        db,
        tenant_id=tenant,
        actor=actor,
        action="runbook.deleted",
        resource_type="runbook",
        resource_id=name,
        detail={"name": name},
        ip=_client_ip(request),
    )
    db.commit()
    return {"deleted": True, "name": name}


__all__ = ["get_runbook_store", "router"]
