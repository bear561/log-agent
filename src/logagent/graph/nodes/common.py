# -*- coding: utf-8 -*-
"""
@File    : src/logagent/graph/nodes/common.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 节点公共工具：事件发送、JSON 解析、证据目录渲染与日志源概览
"""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from langgraph.config import get_stream_writer
from pydantic import BaseModel

from logagent.llm.untrusted import escape_untrusted_tags
from logagent.models.incident import Evidence, EvidenceKind
from logagent.utils.excerpt import summarize_stack_trace, truncate_middle

ModelT = TypeVar("ModelT", bound=BaseModel)

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def emit(event: dict[str, Any]) -> None:
    """推送自定义流事件（SSE/CLI 进度）；非流式环境下为空操作。"""
    try:
        writer = get_stream_writer()
    except Exception:
        return
    if writer is not None:
        writer(event)


def parse_json_model(model: type[ModelT], text: str) -> ModelT:
    """解析 LLM 回复中的 JSON，容忍代码围栏和多余文字。"""
    cleaned = _FENCE.sub("", text.strip()).strip()
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("回复中没有 JSON 对象") from None
        payload = json.loads(cleaned[start : end + 1])
    return model.model_validate(payload)


_CATALOG_EXCERPT_LIMITS = {
    EvidenceKind.LOG: 1200,
    EvidenceKind.CODE: 1200,
}
_CATALOG_DEFAULT_EXCERPT = 600


def render_evidence_catalog(
    evidence: list[Evidence], max_excerpt: int | None = None
) -> str:
    """把证据列表渲染为带不可信内容包裹标记的目录文本，供模型引用。"""
    if not evidence:
        return "<evidence_catalog empty=\"true\" />"
    lines: list[str] = []
    for item in evidence:
        limit = (
            max_excerpt
            if max_excerpt is not None
            else _CATALOG_EXCERPT_LIMITS.get(item.kind, _CATALOG_DEFAULT_EXCERPT)
        )
        if item.kind is EvidenceKind.LOG:
            excerpt = summarize_stack_trace(item.excerpt, limit)
        else:
            excerpt = truncate_middle(item.excerpt, limit)
        lines.append(
            f"[{item.id}] kind={item.kind.value} source={item.source} "
            f"locator={item.locator}\n{excerpt}"
        )
    body = escape_untrusted_tags("\n---\n".join(lines))
    return f"<untrusted_evidence_catalog>\n{body}\n</untrusted_evidence_catalog>"


def analyst_shared_context(state: Any) -> dict[str, Any]:
    """分析员共享上下文：Critic 提示、已合并证据摘要与既有假设。"""
    evidence = state.get("evidence") or []
    shared: dict[str, Any] = {
        "verification_hints": list(
            state.get("verification_hints") or []
        ),
        "existing_evidence": [
            {
                "id": item.id,
                "kind": item.kind.value,
                "locator": item.locator[:300],
            }
            for item in evidence[:40]
        ],
    }
    draft = state.get("draft")
    if draft is not None:
        shared["previous_hypotheses"] = [
            {
                "id": item.id,
                "title": item.title,
                "mechanism": item.mechanism,
                "evidence_ids": item.evidence_ids,
            }
            for item in draft.hypotheses
        ]
    return shared


def sources_overview(registry) -> str:
    """列出已注册日志源及其查询能力，供规划/日志分析提示词参考。"""
    lines: list[str] = []
    for source in registry.all():
        caps = source.capabilities()
        lines.append(
            f"{source.name} (search={caps.search}, aggregate={caps.aggregate}, "
            f"max_range_hours={caps.max_range_hours})"
        )
    return "\n".join(lines) or "<无可用日志源>"


__all__ = [
    "analyst_shared_context",
    "emit",
    "parse_json_model",
    "render_evidence_catalog",
    "sources_overview",
]
