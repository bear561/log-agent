# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/routes/sources.py
@Time    : 2026-12-02
@Author  : Xiong Jie
@Desc    : 日志源 API 路由：列出已注册日志源及其能力与健康状态
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from logagent.api.deps import get_registry, require_api_token, tenant_id
from logagent.sources import SourceRegistry

router = APIRouter(
    prefix="/v1/sources",
    tags=["sources"],
    dependencies=[Depends(require_api_token)],
)


@router.get("")
async def list_sources(
    registry: SourceRegistry = Depends(get_registry),
    tenant: str = Depends(tenant_id),
) -> dict[str, object]:
    sources = []
    for source in registry.all():
        sources.append(
            {
                "name": source.name,
                "capabilities": source.capabilities().model_dump(),
                "healthy": await source.health(),
            }
        )
    return {"tenant": tenant, "sources": sources}
