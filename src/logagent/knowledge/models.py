# -*- coding: utf-8 -*-
"""
@File    : src/logagent/knowledge/models.py
@Time    : 2026-12-20
@Author  : Xiong Jie
@Desc    : 知识检索领域模型：Runbook 切块/命中与历史案例命中
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class RunbookChunk(BaseModel):
    id: str
    tenant_id: str
    path: str
    title: str
    heading: str
    start_line: int
    end_line: int
    content: str


class RunbookHit(BaseModel):
    id: str
    path: str
    title: str
    heading: str
    start_line: int
    end_line: int
    score: float
    excerpt: str


class CaseHit(BaseModel):
    incident_id: str
    title: str
    service: str | None = None
    score: float
    summary: str
    excerpt: str
    rating: str | None = None
    curated: bool = False


class RunbookDocument(BaseModel):
    name: str
    content: str = ""
    size_bytes: int
    modified_at: datetime


__all__ = [
    "CaseHit",
    "RunbookChunk",
    "RunbookDocument",
    "RunbookHit",
]
