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
    return build_registry(get_settings())


async def tenant_id(x_tenant_id: str | None = Header(default=None)) -> str:
    """从请求中解析租户；后续由认证中间件加固。"""
    return x_tenant_id or get_settings().default_tenant


async def require_api_token(authorization: str | None = Header(default=None)) -> None:
    """静态 Bearer Token 校验；P2 将由 OIDC/JWT 替代。"""
    expected = get_settings().api_token
    if not expected:
        return
    if authorization != f"Bearer {expected}":
        raise HTTPException(
            status_code=401,
            detail="invalid or missing token",
            headers={"WWW-Authenticate": "Bearer"},
        )
