# -*- coding: utf-8 -*-
"""
@File    : src/logagent/incidents/fingerprint.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警指纹：租户 + 服务 + 告警名 + 稳定标签的 sha1
"""

from __future__ import annotations

import hashlib

from logagent.models.incident import AlertPayload

VOLATILE_LABELS = frozenset({"severity"})


def compute_fingerprint(tenant_id: str, alert: AlertPayload) -> str:
    """生成去重指纹；severity 变化不改变指纹，标签顺序无关。"""
    labels = sorted(
        (key, value)
        for key, value in alert.labels.items()
        if key not in VOLATILE_LABELS
    )
    parts = [
        tenant_id,
        alert.service or "",
        alert.name,
        *(f"{key}={value}" for key, value in labels),
    ]
    return hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()


__all__ = ["VOLATILE_LABELS", "compute_fingerprint"]