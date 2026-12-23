# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/deps.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : API 依赖注入：日志源注册表、租户解析与 API Token 校验
"""

from __future__ import annotations

from functools import lru_cache

from fastapi import Header, HTTPException

from logagent.config import get_settings
from logagent.sources import SourceRegistry, build_registry


@lru_cache(maxsize=1)
def get_registry() -> SourceRegistry:
    """进程内缓存的日志源注册表（仅环境变量配置，不含租户动态配置）。"""
    return build_registry(get_settings())


async def tenant_id(x_tenant_id: str | None = Header(default=None)) -> str:
    """解析租户：优先使用 X-Tenant-Id，缺省回退到配置的默认租户。"""
    return x_tenant_id or get_settings().default_tenant


async def require_api_token(authorization: str | None = Header(default=None)) -> None:
    """校验静态 Bearer Token；未配置 LOGAGENT_API_TOKEN 时不启用鉴权。"""
    expected = get_settings().api_token
    if not expected:
        return
    if authorization != f"Bearer {expected}":
        raise HTTPException(
            status_code=401,
            detail="invalid or missing token",
            headers={"WWW-Authenticate": "Bearer"},
        )
