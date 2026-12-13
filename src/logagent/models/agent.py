# -*- coding: utf-8 -*-
"""
@File    : src/logagent/models/agent.py
@Time    : 2026-12-13
@Author  : Xiong Jie
@Desc    : Agent 领域模型：调查计划、聊天回答与节点错误
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator, model_validator

from logagent.models.incident import Confidence
from logagent.utils.time import ensure_utc


class InvestigationPlan(BaseModel):
    """规划器输出：取证的时间窗、范围与重点。"""

    objective: str = ""
    start: datetime
    end: datetime
    services: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    notes: str = ""

    @field_validator("start", "end")
    @classmethod
    def _validate_time(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _check_window(self) -> InvestigationPlan:
        if self.start >= self.end:
            raise ValueError("start 必须早于 end")
        return self


class ChatAnswer(BaseModel):
    """对话式排查结果。所有论断必须引用证据 ID。"""

    answer: str
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: Confidence = Confidence.LOW
    follow_ups: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)

    def dangling_evidence_ids(self, known_ids: set[str]) -> list[str]:
        return [item for item in self.evidence_ids if item not in known_ids]


class NodeError(BaseModel):
    node: str
    message: str
    transient: bool = False


__all__ = ["ChatAnswer", "InvestigationPlan", "NodeError"]
