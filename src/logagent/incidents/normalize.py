# -*- coding: utf-8 -*-
"""
@File    : src/logagent/incidents/normalize.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警 Webhook 归一化：多平台映射、脱敏、截断与大小限制
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from logagent.llm.redact import redact
from logagent.models.incident import AlertPayload
from logagent.utils.time import ensure_utc, parse_time, utcnow

MAX_LABEL_CHARS = 2048
MAX_ANNOTATION_CHARS = 8192
MAX_NAME_CHARS = 512
MAX_SERVICE_CHARS = 255
MAX_EVENT_KEY_CHARS = 255


class AlertNormalizationError(ValueError):
    """告警负载无法归一化。"""


class UnsupportedProvider(AlertNormalizationError):
    """不支持的告警平台。"""


def _clean(value: Any, limit: int) -> str | None:
    """标量转字符串，截断后脱敏；非标量返回 None。"""
    if isinstance(value, str):
        text = value
    elif isinstance(value, (int, float, bool)):
        text = str(value)
    else:
        return None
    return redact(text[:limit])


def _string_map(value: Any, limit: int) -> dict[str, str]:
    """把 dict 中的标量值清洗为脱敏后的字符串映射，非法项直接丢弃。"""
    if not isinstance(value, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key, raw in value.items():
        if not isinstance(key, str):
            continue
        item = _clean(raw, limit)
        if item is not None:
            cleaned[key] = item
    return cleaned


def _parse_alert_time(value: Any, now: datetime) -> datetime:
    """解析告警时间；缺失或格式非法时退回当前时间。"""
    if isinstance(value, str) and value.strip():
        try:
            return parse_time(value, now=now)
        except ValueError:
            return now
    return now


def _alert_from_item(
    item: dict[str, Any], *, source: str, default_status: Any, now: datetime
) -> AlertPayload:
    """把单条原始告警映射为 AlertPayload，兼容 Alertmanager/Grafana/generic 字段。"""
    labels = _string_map(item.get("labels"), MAX_LABEL_CHARS)
    annotations = _string_map(item.get("annotations"), MAX_ANNOTATION_CHARS)

    name = _clean(labels.get("alertname") or item.get("name"), MAX_NAME_CHARS) or "unknown"
    service = (
        labels.get("service")
        or labels.get("app")
        or labels.get("job")
        or _clean(item.get("service"), MAX_SERVICE_CHARS)
    )
    severity = (
        labels.get("severity")
        or _clean(item.get("severity"), MAX_NAME_CHARS)
        or "warning"
    )

    raw_status = item.get("status") or default_status or "firing"
    status: Literal["firing", "resolved"] = (
        "resolved" if raw_status == "resolved" else "firing"
    )

    starts_at = _parse_alert_time(
        item.get("startsAt") or item.get("starts_at"), now
    )
    event_key = _clean(
        item.get("fingerprint") or item.get("event_id") or labels.get("fingerprint"),
        MAX_EVENT_KEY_CHARS,
    )
    raw = {
        "labels": labels,
        "annotations": annotations,
        "status": status,
        "starts_at": starts_at.isoformat(),
    }
    return AlertPayload(
        source=source,
        name=name,
        status=status,
        severity=severity,
        service=service,
        labels=labels,
        annotations=annotations,
        starts_at=starts_at,
        event_key=event_key,
        raw=raw,
    )


def _extract_items(
    provider: str, payload: dict[str, Any], max_alerts: int
) -> list[dict[str, Any]]:
    """校验并取出告警列表；generic 平台兼容单条对象负载。"""
    if provider == "generic" and "alerts" not in payload:
        items: Any = [payload]
    else:
        items = payload.get("alerts")
        if not isinstance(items, list) or not items:
            raise AlertNormalizationError("告警负载缺少非空 alerts 列表")
    if len(items) > max_alerts:
        raise AlertNormalizationError(
            f"单次告警数超过上限 {max_alerts}（实际 {len(items)}）"
        )
    for item in items:
        if not isinstance(item, dict):
            raise AlertNormalizationError("alerts 中的每一项必须是对象")
    return items


def normalize_alerts(
    provider: str,
    payload: dict[str, Any],
    *,
    now: datetime | None = None,
    max_alerts: int = 100,
) -> list[AlertPayload]:
    """把任意支持的告警平台负载归一化为 AlertPayload 列表。

    整包先校验再返回，任何一条非法都不会产生部分结果。
    """
    if provider not in {"alertmanager", "grafana", "generic", "scanner"}:
        raise UnsupportedProvider(f"不支持的告警平台: {provider}")
    if not isinstance(payload, dict):
        raise AlertNormalizationError("告警负载必须是 JSON 对象")

    current = ensure_utc(now) if now is not None else utcnow()
    items = _extract_items(provider, payload, max_alerts)
    default_status = payload.get("status")
    return [
        _alert_from_item(
            item, source=provider, default_status=default_status, now=current
        )
        for item in items
    ]


__all__ = [
    "AlertNormalizationError",
    "MAX_ANNOTATION_CHARS",
    "MAX_LABEL_CHARS",
    "UnsupportedProvider",
    "normalize_alerts",
]