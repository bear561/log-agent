# -*- coding: utf-8 -*-
"""
@File    : src/logagent/scanners/models.py
@Time    : 2026-12-24
@Author  : Xiong Jie
@Desc    : 日志异常扫描规则与扫描结果模型
"""

from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from logagent.models.log import normalize_level

_RULE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class ScanRule(BaseModel):
    """单条日志异常扫描规则：在时间窗内按级别/关键词搜索并阈值判定。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    services: list[str] = Field(default_factory=list)
    log_sources: list[str] = Field(default_factory=list)
    levels: list[str] = Field(
        default_factory=lambda: ["error", "fatal", "critical"]
    )
    keywords: list[str] = Field(default_factory=list)
    threshold: int = Field(default=1, ge=1, le=500)
    window_minutes: int | None = Field(default=None, ge=1, le=1440)
    severity: str = Field(default="warning", min_length=1, max_length=32)

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not _RULE_NAME_RE.match(cleaned):
            raise ValueError(
                "规则名需以小写字母或数字开头，仅含小写字母、数字、点、下划线、短横线"
            )
        return cleaned

    @field_validator("levels")
    @classmethod
    def _normalize_levels(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            level = normalize_level(value)
            if level and level not in cleaned:
                cleaned.append(level)
        return cleaned

    @field_validator("services", "log_sources", "keywords")
    @classmethod
    def _clean_strings(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            text = value.strip()
            if text and text not in cleaned:
                cleaned.append(text)
        return cleaned

    @field_validator("severity")
    @classmethod
    def _clean_severity(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("severity 不能为空")
        return cleaned


class ScanFinding(BaseModel):
    """一次规则命中后创建或合并的事故摘要。"""

    tenant_id: str
    service: str
    rule: str
    sources: list[str] = Field(default_factory=list)
    matched: int
    threshold: int
    window_start: datetime
    window_end: datetime
    incident_id: str
    decision: str


class ScanReport(BaseModel):
    """一次扫描的汇总结果。"""

    scanned_tenants: int = 0
    scanned_services: int = 0
    findings: list[ScanFinding] = Field(default_factory=list)
    skipped_active: int = 0
    errors: list[str] = Field(default_factory=list)


__all__ = ["ScanFinding", "ScanReport", "ScanRule"]
