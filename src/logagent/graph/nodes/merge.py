# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/merge.py
@Time    : 2026-12-19
@Author  : Xiong Jie
@Desc    : 证据合并节点：去重、稳定排序、重编号为可引用的 ev-xxxx
"""

from __future__ import annotations

from typing import Any

from logagent.graph.deps import GraphDeps
from logagent.graph.nodes.common import emit
from logagent.graph.state import AgentState
from logagent.models.incident import Evidence

MAX_MERGED_EVIDENCE = 80
_KIND_ORDER = {
    "log": 0,
    "code": 1,
    "change": 2,
    "knowledge": 3,
    "metric": 4,
}


def merge_evidence_items(items: list[Evidence]) -> list[Evidence]:
    """按证据类型排序、按 (kind, locator) 去重，并重新编号为 ev-xxxx（上限 80 条）。"""
    indexed = list(enumerate(items))
    indexed.sort(
        key=lambda pair: (
            _KIND_ORDER.get(pair[1].kind.value, 9),
            pair[0],
        )
    )
    merged: list[Evidence] = []
    seen: set[tuple[str, str]] = set()
    for _index, item in indexed:
        key = (item.kind.value, item.locator)
        if key in seen:
            continue
        seen.add(key)
        if len(merged) >= MAX_MERGED_EVIDENCE:
            break
        merged.append(
            item.model_copy(update={"id": f"ev-{len(merged) + 1:04d}"})
        )
    return merged


def make_merge_evidence_node(deps: GraphDeps):
    """创建证据合并节点（闭包绑定运行时依赖）。"""
    async def merge_evidence_node(state: AgentState) -> dict[str, Any]:
        """汇总各分析员产出的 pending_evidence，合并后写入 state.evidence。"""
        pending = state.get("pending_evidence") or []
        merged = merge_evidence_items(pending)
        emit(
            {
                "type": "progress",
                "node": "merge_evidence",
                "detail": f"合并证据 {len(merged)} 条",
            }
        )
        return {"evidence": merged, "budget": state["budget"]}

    return merge_evidence_node


__all__ = [
    "MAX_MERGED_EVIDENCE",
    "make_merge_evidence_node",
    "merge_evidence_items",
]
