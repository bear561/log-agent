# -*- coding: utf-8 -*-
"""
@File    : src/logagent/utils/aio.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 异步事件循环适配：Windows 上从 Proactor 切换到 Selector
"""

from __future__ import annotations

import asyncio
import sys


def use_selector_event_loop() -> None:
    """psycopg 异步（LangGraph PostgresSaver）无法运行在 Windows 默认的
    ProactorEventLoop 上。需在事件循环创建前调用（worker/CLI 入口）。
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


__all__ = ["use_selector_event_loop"]
