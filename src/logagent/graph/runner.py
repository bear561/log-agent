# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/runner.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 图运行封装：运行配置、事件迭代与最终状态获取
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any


def run_config(thread_id: str) -> dict[str, Any]:
    """生成 LangGraph 调用配置：thread_id 同时用作检查点与事件流隔离键。"""
    return {"configurable": {"thread_id": thread_id}}


async def iter_run_events(
    graph, input_state: Any, thread_id: str
) -> AsyncIterator[dict[str, Any]]:
    """产出图运行过程中的标准化进度事件。

    合并节点自定义事件（progress/tool_call/plan/answer）与节点完成标记。
    用同一 thread_id 再次调用时，会从最后一个检查点恢复，而非重跑已完成节点。
    """
    async for mode, chunk in graph.astream(
        input_state, run_config(thread_id), stream_mode=["custom", "updates"]
    ):
        if mode == "custom":
            yield dict(chunk)
        elif mode == "updates":
            for node in chunk:
                if isinstance(node, str):
                    yield {"type": "node_finished", "node": node}


async def final_state(graph, thread_id: str):
    """读取指定线程最后一个检查点的完整状态快照。"""
    return await graph.aget_state(run_config(thread_id))


__all__ = ["final_state", "iter_run_events", "run_config"]
