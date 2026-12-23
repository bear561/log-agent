# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/sse.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Server-Sent Events 消息序列化辅助
"""

from __future__ import annotations

import json
from typing import Any


# SSE 事件格式：event 行 + data 行，以空行结束
def sse_message(event: str, data: dict[str, Any]) -> str:
    """把事件名与数据序列化为一条 SSE 消息帧。"""
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

__all__ = ["SSE_HEADERS", "sse_message"]
