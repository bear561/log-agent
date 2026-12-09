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