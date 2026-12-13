# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/health.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 健康检查路由：存活探针与就绪探针
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from logagent.storage.db import check_database

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz() -> dict[str, str]:
    if not check_database():
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready", "database": "ok"}
