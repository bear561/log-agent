# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/runner.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 图运行封装：运行配置、事件迭代与最终状态获取
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, NamedTuple


class ExecutionPlan(NamedTuple):
    """一次图调用的执行计划：传给图的输入，以及是否需要真正执行。"""

    graph_input: Any
    should_execute: bool


def run_config(thread_id: str) -> dict[str, Any]:
    """生成 LangGraph 调用配置：thread_id 同时用作检查点与事件流隔离键。"""
    return {"configurable": {"thread_id": thread_id}}


async def resolve_graph_input(graph, thread_id: str, state: Any) -> ExecutionPlan:
    """按检查点状态决定本次调用如何执行。

    - 存在待执行节点（崩溃或中断）：``(None, True)``，从最后一个检查点续跑；
    - 检查点已跑完（结果尚未落库）：``(None, False)``，直接复用最终状态。
      用新输入重跑会把上一轮的 ``pending_evidence``（``operator.add`` reducer）
      合并进新一轮，并重复消耗 token；
    - 无检查点：``(state, True)``，全新执行。
    """
    existing = await graph.aget_state(run_config(thread_id))
    if existing.next:
        return ExecutionPlan(None, True)
    if existing.values:
        return ExecutionPlan(None, False)
    return ExecutionPlan(state, True)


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


__all__ = [
    "ExecutionPlan",
    "final_state",
    "iter_run_events",
    "resolve_graph_input",
    "run_config",
]
