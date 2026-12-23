# -*- coding: utf-8 -*-
"""
@File    : src/logagent/sources/querying.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 通用查询执行：字段匹配、过滤、限制、排序与聚合
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from logagent.models.log import Bucket, FieldFilter, FieldOp, LogEvent, LogQuery, normalize_level


def get_field(event: LogEvent, name: str) -> Any:
    """按字段名读取日志事件属性，支持 attrs.* 嵌套路径。"""
    if name in {"ts", "timestamp", "time"}:
        return event.ts
    if name == "service":
        return event.service
    if name == "level":
        return event.level
    if name == "message":
        return event.message
    if name == "trace_id":
        return event.trace_id
    if name == "span_id":
        return event.span_id
    if name == "host":
        return event.host
    if name == "raw":
        return event.raw
    if name.startswith("attrs."):
        current: Any = event.attrs
        for part in name.split(".")[1:]:
            if not isinstance(current, dict):
                return None
            current = current.get(part)
        return current
    return event.attrs.get(name)


def _equals(left: Any, right: Any) -> bool:
    """忽略大小写与首尾空白比较两个值（None 只等于 None）。"""
    if left is None or right is None:
        return left is right
    return str(left).strip().lower() == str(right).strip().lower()


def _match_filter(event: LogEvent, flt: FieldFilter) -> bool:
    """按操作符执行单字段过滤（EQ/NE/CONTAINS/PREFIX/IN/RANGE）。"""
    left = get_field(event, flt.field)
    right = flt.value

    if flt.op == FieldOp.EQ:
        return _equals(left, right)
    if flt.op == FieldOp.NE:
        return not _equals(left, right)
    if flt.op == FieldOp.CONTAINS:
        return right is not None and str(right).lower() in str(left or "").lower()
    if flt.op == FieldOp.PREFIX:
        return right is not None and str(left or "").lower().startswith(str(right).lower())
    if flt.op == FieldOp.IN:
        return isinstance(right, (list, tuple, set)) and any(_equals(left, item) for item in right)
    if flt.op == FieldOp.RANGE:
        if not isinstance(right, (list, tuple)) or len(right) != 2 or left is None:
            return False
        low, high = right
        try:
            return low <= left <= high
        except TypeError:
            return str(low) <= str(left) <= str(high)
    return False


def matches(event: LogEvent, query: LogQuery) -> bool:
    """判断事件是否满足查询的时间窗、服务、级别、过滤条件与关键词。"""
    if not (query.start <= event.ts <= query.end):
        return False

    if query.services:
        services = {service.lower() for service in query.services}
        if not event.service or event.service.lower() not in services:
            return False

    if query.levels:
        levels = {normalize_level(level) for level in query.levels}
        if normalize_level(event.level) not in levels:
            return False

    for flt in query.filters:
        if not _match_filter(event, flt):
            return False

    if query.keywords:
        haystack = " ".join(
            [
                event.message or "",
                event.raw or "",
                json.dumps(event.attrs, ensure_ascii=False, default=str),
            ]
        ).lower()
        if any(keyword.lower() not in haystack for keyword in query.keywords):
            return False

    return True


def filter_events(events: list[LogEvent], query: LogQuery) -> list[LogEvent]:
    """过滤出满足查询条件的事件。"""
    return [event for event in events if matches(event, query)]


def apply_query(events: list[LogEvent], query: LogQuery) -> list[LogEvent]:
    """内存执行查询：过滤、按时间排序并截断到 limit。"""
    matched = filter_events(events, query)
    matched.sort(key=lambda event: event.ts, reverse=query.order == "desc")
    return matched[: query.limit]


def aggregate_events(
    events: list[LogEvent], query: LogQuery, group_by: list[str]
) -> list[Bucket]:
    """按 group_by 字段对匹配事件分组计数，按计数倒序返回。"""
    counts: dict[tuple[str, ...], int] = defaultdict(int)
    for event in filter_events(events, query):
        key = tuple(str(get_field(event, field) or "") for field in group_by)
        counts[key] += 1

    buckets = [
        Bucket(key=dict(zip(group_by, key, strict=True)), count=count)
        for key, count in counts.items()
    ]
    buckets.sort(key=lambda bucket: bucket.count, reverse=True)
    return buckets
