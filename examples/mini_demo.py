# -*- coding: utf-8 -*-
"""
@File    : examples/mini_demo.py
@Time    : 2026-12-29
@Author  : Xiong Jie
@Desc    : 最小示例：不启动服务、不调用 LLM，直接走一遍「填表 → 查日志 → 统一事件」
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from logagent.models.log import LogQuery  # noqa: E402
from logagent.sources.fake import FakeSource  # noqa: E402


async def main() -> None:
    source = FakeSource()  # 内存里的演示日志源，相当于一个「翻译官」
    now = datetime.now(UTC)

    query = LogQuery(  # 这就是给 AI 填的那张「表」
        services=["payment-api"],
        levels=["error"],
        start=now - timedelta(hours=6),
        end=now,
        limit=5,
    )
    events = await source.search(query)  # 翻译官把表变成查询，再返回统一格式

    print(f"查到 {len(events)} 条：")
    for event in events:
        print(f"- {event.ts:%H:%M:%S} [{event.level}] {event.service}: {event.message}")


if __name__ == "__main__":
    asyncio.run(main())
