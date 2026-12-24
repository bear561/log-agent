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
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from logagent.api.deps import require_api_token, tenant_id
from logagent.api.queue import enqueue_job
from logagent.api.sse import SSE_HEADERS, sse_message
from logagent.catalog.models import SERVICE_NAME_PATTERN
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
    service: str | None = Field(default=None, max_length=128)
    services: list[str] = Field(default_factory=list, max_length=20)
    since: str | None = Field(default=None, description="now / 30m / 2h / ISO8601")
    until: str | None = None

    @field_validator("service")
    @classmethod
    def _normalize_service(cls, value: str | None) -> str | None:
        """去除单服务字段首尾空白，空串视为未指定。"""
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("services")
    @classmethod
    def _normalize_services(cls, values: list[str]) -> list[str]:
        """校验并去重多选服务名，保持用户选择顺序。"""
        cleaned: list[str] = []
        for value in values:
            name = value.strip()
            if not SERVICE_NAME_PATTERN.match(name):
                raise ValueError(f"非法服务名: {value!r}")
            if name not in cleaned:
                cleaned.append(name)
        return cleaned


async def enqueue_run(run_id: str) -> None:
    """投递一次聊天运行；job_id 复用 run_id 避免重复入队。"""
    # 用 run_id 作为 job_id：重复投递不会产生重复任务
    await enqueue_job("run_chat", run_id, job_id=f"chat:{run_id}")


def _get_run(db: Session, run_id: str, tenant: str) -> AgentRun:
    """按租户读取运行记录，跨租户或不存在统一返回 404。"""
    run = (
        db.query(AgentRun)
        .filter(AgentRun.id == run_id, AgentRun.tenant_id == tenant)
        .first()
    )
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return run


def _run_status(run_id: str, tenant: str) -> str | None:
    """在独立会话中查询运行状态，供 SSE 心跳检测 worker 是否已结束。"""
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
    """创建聊天运行记录并异步投递 worker；LLM 未配置返回 503。"""
    settings = get_settings()
    if not (settings.llm_api_key and settings.llm_model):
        raise HTTPException(status_code=503, detail=_LLM_NOT_CONFIGURED)

    payload = body.model_dump()
    selected = list(payload.get("services") or [])
    if payload.get("service") and payload["service"] not in selected:
        selected.insert(0, payload["service"])
    payload["services"] = selected
    run = AgentRun(
        tenant_id=tenant,
        kind="chat",
        status="queued",
        input=payload,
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
    """返回运行状态、答案、证据与 token 统计。"""
    run = _get_run(db, run_id, tenant)
    return {
        "run_id": run.id,
        "status": run.status,
        "answer": run.output,
        "evidence": run.evidence or [],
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
    """通过 SSE 回放/实时推送本次运行事件；无终止事件时以数据库状态兜底收尾。"""
    _get_run(db, run_id, tenant)

    async def stream():
        """从 Redis Stream 持续读取事件并转为 SSE，每 5 秒无事件发一次心跳。"""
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
