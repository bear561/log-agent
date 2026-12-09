from __future__ import annotations

from functools import lru_cache

from fastapi import Header, HTTPException

from logagent.config import get_settings
from logagent.sources import SourceRegistry, build_registry


@lru_cache(maxsize=1)
def get_registry() -> SourceRegistry:
    return build_registry(get_settings())


async def tenant_id(x_tenant_id: str | None = Header(default=None)) -> str:
    """Resolve tenant from the request; auth middleware will harden this later."""
    return x_tenant_id or get_settings().default_tenant


async def require_api_token(authorization: str | None = Header(default=None)) -> None:
    """Static bearer-token gate. Replaced by OIDC/JWT in P2."""
    expected = get_settings().api_token
    if not expected:
        return
    if authorization != f"Bearer {expected}":
        raise HTTPException(
            status_code=401,
            detail="invalid or missing token",
            headers={"WWW-Authenticate": "Bearer"},
        )