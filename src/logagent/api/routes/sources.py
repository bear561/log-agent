# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/sources.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 日志源 API 路由：列出已注册日志源及其能力与健康状态
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from logagent.api.deps import require_api_token, tenant_id
from logagent.config import get_settings
from logagent.sources import build_registry
from logagent.sources.configs import aclose_source

router = APIRouter(
    prefix="/v1/sources",
    tags=["sources"],
    dependencies=[Depends(require_api_token)],
)


@router.get("")
async def list_sources(
    tenant: str = Depends(tenant_id),
) -> dict[str, object]:
    """构建当前租户的日志源注册表，返回各源能力与即时健康状态。"""
    registry = build_registry(get_settings(), tenant_id=tenant)
    sources = []
    try:
        for source in registry.all():
            sources.append(
                {
                    "name": source.name,
                    "capabilities": source.capabilities().model_dump(),
                    "healthy": await source.health(),
                }
            )
    finally:
        for source in registry.all():
            await aclose_source(source)
    return {"tenant": tenant, "sources": sources}
