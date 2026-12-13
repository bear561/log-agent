# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/chat.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 聊天（调查）API：创建运行、查询状态与 SSE 事件流
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import redis.asyncio as aioredis
from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from logagent.api.deps import require_api_token, tenant_id
from logagent.api.sse import SSE_HEADERS, sse_message
from logagent.config import get_settings
from logagent.storage.db import get_db, session_scope
from logagent.storage.models import AgentRun
from logagent.worker.events import event_key

router = APIRouter(
    prefix="/v1/chat",
    tags=["chat"],
    dependencies=[Depends(require_api_token)],
)

_LLM_NOT_CONFIGURED = (
    "LLM 未配置：请设置 LOGAGENT_LLM_API_KEY 与 LOGAGENT_LLM_MODEL"
    "（OpenAI 兼容端点还需 LOGAGENT_LLM_BASE_URL）"
)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    service: str | None = None
    since: str | None = Field(default=None, description="now / 30m / 2h / ISO8601")
    until: str | None = None


# 进程内复用 Arq 连接池，避免每次请求都建连
_arq_pool: ArqRedis | None = None
_arq_lock = asyncio.Lock()


async def get_arq_pool() -> ArqRedis:
    global _arq_pool
    async with _arq_lock:
        if _arq_pool is None:
            _arq_pool = await create_pool(
                RedisSettings.from_dsn(get_settings().redis_url)
            )
    return _arq_pool


async def enqueue_run(run_id: str) -> None:
    # 用 run_id 作为 job_id：重复投递不会产生重复任务
    pool = await get_arq_pool()
    await pool.enqueue_job("run_chat", run_id, _job_id=f"chat:{run_id}")


def _get_run(db: Session, run_id: str, tenant: str) -> AgentRun:
    run = (
        db.query(AgentRun)
        .filter(AgentRun.id == run_id, AgentRun.tenant_id == tenant)
        .first()
    )
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return run


def _run_status(run_id: str, tenant: str) -> str | None:
    with session_scope() as session:
        run = (
            session.query(AgentRun)
            .filter(AgentRun.id == run_id, AgentRun.tenant_id == tenant)
            .first()
        )
        return run.status if run else None


@router.post("", status_code=202)
async def create_chat(
    body: ChatRequest,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    if not (settings.llm_api_key and settings.llm_model):
        raise HTTPException(status_code=503, detail=_LLM_NOT_CONFIGURED)

    run = AgentRun(
        tenant_id=tenant,
        kind="chat",
        status="queued",
        input=body.model_dump(),
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    try:
        await enqueue_run(run.id)
    except Exception as exc:
        run.status = "failed"
        run.error = f"投递队列失败: {exc}"
        db.commit()
        raise HTTPException(
            status_code=503, detail=f"队列不可用（Redis）: {exc}"
        ) from exc

    return {
        "run_id": run.id,
        "status": run.status,
        "events": f"/v1/chat/{run.id}/events",
        "result": f"/v1/chat/{run.id}",
    }


@router.get("/{run_id}")
async def get_chat(
    run_id: str,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    run = _get_run(db, run_id, tenant)
    return {
        "run_id": run.id,
        "status": run.status,
        "answer": run.output,
        "error": run.error,
        "tokens_in": run.tokens_in,
        "tokens_out": run.tokens_out,
        "model": run.model,
        "prompt_version": run.prompt_version,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


@router.get("/{run_id}/events")
async def chat_events(
    run_id: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    _get_run(db, run_id, tenant)

    async def stream():
        settings = get_settings()
        redis = aioredis.from_url(settings.redis_url, decode_responses=True)
        key = event_key(run_id)
        last_id = "0"
        try:
            while True:
                if await request.is_disconnected():
                    break
                entries = await redis.xread({key: last_id}, count=100, block=5000)
                if not entries:
                    # 心跳：若 worker 异常退出且没有终止事件，则回退到数据库中的运行状态。
                    status = await asyncio.to_thread(_run_status, run_id, tenant)
                    if status in ("succeeded", "failed"):
                        yield sse_message("done", {"status": status, "source": "db"})
                        break
                    yield ": heartbeat\n\n"
                    continue
                for _stream_name, messages in entries:
                    for message_id, fields in messages:
                        last_id = message_id
                        try:
                            event = json.loads(fields["data"])
                        except (KeyError, json.JSONDecodeError):
                            continue
                        yield sse_message(event.get("type", "message"), event)
                        if event.get("type") == "done":
                            return
        finally:
            await redis.aclose()

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)
