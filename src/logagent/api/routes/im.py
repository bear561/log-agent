# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/im.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : P7a IM 机器人入站 Webhook：验签、归一化、创建异步排查并入队 run_chat
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from logagent.api.deps import tenant_id
from logagent.api.queue import enqueue_job
from logagent.config import get_settings
from logagent.im.bot import IMMessageError, normalize_im_payload
from logagent.observability.audit import record_audit
from logagent.security.signing import SignatureError, verify_signature
from logagent.storage.db import get_db
from logagent.storage.models import AgentRun

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/v1/im", tags=["im"])


def _declared_too_large(value: str | None, limit: int) -> bool:
    """在读取 body 前按 Content-Length 拒绝超大请求。"""
    if not value:
        return False
    try:
        return int(value) > limit
    except ValueError:
        return False


def _client_ip(request: Request) -> str | None:
    """取客户端 IP 供审计记录使用。"""
    return request.client.host if request.client else None


@router.post("/{provider}", status_code=202)
async def inbound_im(
    provider: str,
    request: Request,
    tenant: str = Depends(tenant_id),
    db: Session = Depends(get_db),
) -> Any:
    """接收 IM 消息：校验大小/签名、归一化提问，创建 AgentRun 并入队 run_chat。"""
    if provider not in ("generic", "slack"):
        raise HTTPException(status_code=404, detail="unsupported im provider")
    settings = get_settings()
    if _declared_too_large(
        request.headers.get("content-length"),
        settings.webhook_max_body_bytes,
    ):
        raise HTTPException(status_code=413, detail="im body too large")
    body = await request.body()
    if len(body) > settings.webhook_max_body_bytes:
        raise HTTPException(status_code=413, detail="im body too large")

    timestamp = request.headers.get("X-Logagent-Timestamp")
    signature = request.headers.get("X-Logagent-Signature")
    if settings.im_bot_secret:
        if not timestamp or not signature:
            raise HTTPException(
                status_code=401, detail="missing signature headers"
            )
        try:
            verify_signature(
                settings.im_bot_secret,
                timestamp,
                body,
                signature,
                now=datetime.now(UTC),
                tolerance_seconds=settings.webhook_signature_tolerance_seconds,
            )
        except SignatureError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
    elif settings.is_prod:
        raise HTTPException(
            status_code=503, detail="im bot secret not configured"
        )

    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(
            status_code=400, detail=f"invalid JSON: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")

    if provider == "slack" and payload.get("type") == "url_verification":
        challenge = payload.get("challenge")
        if not isinstance(challenge, str) or not challenge:
            raise HTTPException(status_code=400, detail="missing challenge")
        return JSONResponse(
            status_code=200, content={"challenge": challenge[:1000]}
        )

    try:
        message = normalize_im_payload(provider, payload)
    except IMMessageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if message is None:
        return JSONResponse(status_code=200, content={"ignored": True})

    if settings.im_bot_secret is None and not settings.is_prod:
        record_audit(
            db,
            tenant_id=tenant,
            actor="im",
            action="im.signature_skipped",
            resource_type="im",
            resource_id=provider,
            detail={"provider": provider},
            ip=_client_ip(request),
        )

    if not (settings.llm_api_key and settings.llm_model):
        db.rollback()
        raise HTTPException(
            status_code=503,
            detail=(
                "LLM 未配置：请设置 LOGAGENT_LLM_API_KEY 与 "
                "LOGAGENT_LLM_MODEL（OpenAI 兼容端点还需 LOGAGENT_LLM_BASE_URL）"
            ),
        )

    run = AgentRun(
        tenant_id=tenant,
        kind="im",
        status="queued",
        input={
            "question": message.text,
            "service": message.service,
            "since": message.since,
            "until": None,
            "im_reply": {
                "provider": message.provider,
                "conversation_id": message.conversation_id,
                "user": message.user,
            },
        },
    )
    db.add(run)
    db.flush()
    record_audit(
        db,
        tenant_id=tenant,
        actor=message.user[:255],
        action="im.message_received",
        resource_type="agent_run",
        resource_id=run.id,
        detail={
            "provider": provider,
            "conversation_id": message.conversation_id,
            "user": message.user,
            "run_id": run.id,
        },
        ip=_client_ip(request),
    )
    db.commit()
    db.refresh(run)

    try:
        await enqueue_job("run_chat", run.id, job_id=f"chat:{run.id}")
    except Exception as exc:
        run.status = "failed"
        run.error = f"投递队列失败: {exc}"[:2000]
        db.commit()
        raise HTTPException(
            status_code=503, detail=f"队列不可用（Redis）: {exc}"
        ) from exc

    return {"run_id": run.id, "status": run.status, "reply": "queued"}


__all__ = ["router"]
