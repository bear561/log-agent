# -*- coding: utf-8 -*-
"""
@File    : src/logagent/incidents/__init__.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : 告警闭环领域包：归一化、指纹、去重、生命周期与入库
"""

from logagent.incidents.fingerprint import compute_fingerprint
from logagent.incidents.normalize import (
    AlertNormalizationError,
    UnsupportedProvider,
    normalize_alerts,
)

__all__ = [
    "AlertNormalizationError",
    "UnsupportedProvider",
    "compute_fingerprint",
    "normalize_alerts",
]