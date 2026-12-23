# -*- coding: utf-8 -*-
"""
@File    : src/logagent/im/bot.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : IM 机器人消息归一化、回复文本构造与出站 Webhook 投递
"""

from __future__ import annotations

import re
from typing import Literal

import httpx
import structlog
from pydantic import BaseModel, Field

from logagent.config import Settings
from logagent.llm.redact import redact

logger = structlog.get_logger(__name__)

_MENTION_RE = re.compile(r"^(?:\s*<@[^>]+>)+\s*")


class IMMessageError(ValueError):
    """IM 入站消息无法归一化。"""


class IMMessage(BaseModel):
    provider: Literal["generic", "slack"]
    text: str = Field(min_length=1, max_length=4000)
    conversation_id: str = Field(min_length=1, max_length=255)
    user: str = "im-user"
    service: str | None = None
    since: str = "2h"


class IMReply(BaseModel):
    provider: str
    conversation_id: str
    run_id: str
    text: str
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: str | None = None
    status: str = "succeeded"


def _clean_optional(value: object, limit: int) -> str | None:
    """清洗可选字符串字段：去空白、截断，空值返回 None。"""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned[:limit] if cleaned else None


def normalize_im_payload(
    provider: str, payload: dict[str, object]
) -> IMMessage | None:
    """把平台入站消息归一化为 IMMessage；应忽略的消息返回 None。"""
    if provider == "generic":
        conv = payload.get("conversation_id") or payload.get("channel")
        if not isinstance(conv, str) or not conv.strip():
            raise IMMessageError("conversation_id is required")
        raw_text = payload.get("text") or payload.get("message")
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise IMMessageError("text is required")
        user = payload.get("user") or payload.get("from") or "im-user"
        return IMMessage(
            provider="generic",
            text=raw_text.strip()[:4000],
            conversation_id=conv.strip()[:255],
            user=str(user)[:255],
            service=_clean_optional(payload.get("service"), 255),
            since=_clean_optional(payload.get("since"), 64) or "2h",
        )

    if provider == "slack":
        event = payload.get("event")
        if not isinstance(event, dict):
            event = payload
        if event.get("bot_id") or event.get("subtype") == "bot_message":
            return None
        raw_text = event.get("text")
        if not isinstance(raw_text, str):
            raise IMMessageError("text is required")
        text = _MENTION_RE.sub("", raw_text).strip()
        if not text:
            return None
        conv = event.get("channel") or event.get("conversation_id")
        if not isinstance(conv, str) or not conv.strip():
            raise IMMessageError("channel is required")
        user = event.get("user") or "slack-user"
        return IMMessage(
            provider="slack",
            text=text[:4000],
            conversation_id=conv.strip()[:255],
            user=str(user)[:255],
        )

    raise IMMessageError("unsupported im provider")


def build_im_reply(
    *,
    provider: str,
    conversation_id: str,
    run_id: str,
    output: dict[str, object] | None,
    error: str | None = None,
    status: str = "succeeded",
) -> IMReply:
    """把运行结果组装为 IM 回复文本（成功带证据引用/置信度，失败给提示）。"""
    answer = output.get("answer") if isinstance(output, dict) else None
    if status == "succeeded" and isinstance(answer, str) and answer.strip():
        evidence_ids = (
            output.get("evidence_ids") if isinstance(output, dict) else None
        )
        ids = (
            [str(item) for item in evidence_ids][:10]
            if isinstance(evidence_ids, list)
            else []
        )
        confidence = (
            str(output.get("confidence"))
            if isinstance(output, dict) and output.get("confidence")
            else None
        )
        lines = ["【logagent 排查结论】", redact(answer)[:3000]]
        if ids:
            lines.append("引用: " + ", ".join(ids))
        if confidence:
            lines.append(f"置信度: {confidence}")
        text = "\n".join(lines)
        return IMReply(
            provider=provider,
            conversation_id=conversation_id,
            run_id=run_id,
            text=redact(text)[:3500],
            evidence_ids=ids,
            confidence=confidence,
            status="succeeded",
        )
    text = f"排查未完成，请稍后重试或联系管理员。run_id={run_id}"
    if error:
        logger.info(
            "im.reply_error_summary", run_id=run_id, error_type="run_failed"
        )
    return IMReply(
        provider=provider,
        conversation_id=conversation_id,
        run_id=run_id,
        text=text,
        status="failed",
    )


async def send_im_reply(
    settings: Settings,
    reply: IMReply,
    *,
    client: httpx.AsyncClient | None = None,
) -> bool:
    """将回复投递到出站 Webhook；未配置 URL 或请求失败返回 False。"""
    url = settings.im_reply_webhook_url
    if not url:
        return False
    payload: dict[str, object]
    if reply.provider == "slack":
        payload = {"channel": reply.conversation_id, "text": reply.text}
    else:
        payload = reply.model_dump(mode="json")
    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=settings.im_reply_timeout_seconds
    )
    try:
        try:
            response = await http.post(url, json=payload)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "im.reply_failed",
                provider=reply.provider,
                run_id=reply.run_id,
                error_type=type(exc).__name__,
            )
            return False
        if not 200 <= response.status_code < 300:
            logger.warning(
                "im.reply_failed",
                provider=reply.provider,
                run_id=reply.run_id,
                status_code=response.status_code,
            )
            return False
        return True
    finally:
        if owns_client:
            await http.aclose()


async def reply_to_im_if_requested(
    settings: Settings,
    run_input: dict[str, object],
    run_id: str,
    *,
    output: dict[str, object] | None,
    error: str | None,
    status: str,
) -> bool:
    """仅当运行输入带有 im_reply 目标时构造并发送回复，返回是否发送成功。"""
    target = run_input.get("im_reply")
    if not isinstance(target, dict):
        return False
    conversation_id = str(target.get("conversation_id") or "")
    if not conversation_id:
        return False
    provider = str(target.get("provider") or "generic")
    reply = build_im_reply(
        provider=provider,
        conversation_id=conversation_id,
        run_id=run_id,
        output=output,
        error=error,
        status=status,
    )
    return await send_im_reply(settings, reply)


__all__ = [
    "IMMessage",
    "IMMessageError",
    "IMReply",
    "build_im_reply",
    "normalize_im_payload",
    "reply_to_im_if_requested",
    "send_im_reply",
]
