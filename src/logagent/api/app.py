from __future__ import annotations

import time

from fastapi import FastAPI, Request, Response

from logagent import __version__
from logagent.api.routes import health, sources
from logagent.config import get_settings
from logagent.observability.logging import configure_logging
from logagent.observability.metrics import (
    HTTP_LATENCY,
    HTTP_REQUESTS,
    prometheus_asgi_app,
)
from logagent.observability.tracing import setup_tracing


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title="logagent",
        version=__version__,
        description="Production-grade log analysis agent",
    )

    @app.middleware("http")
    async def record_http_metrics(request: Request, call_next) -> Response:
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            route = request.scope.get("route")
            path = getattr(route, "path", request.url.path)
            HTTP_REQUESTS.labels(request.method, path, "500").inc()
            raise

        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        HTTP_REQUESTS.labels(request.method, path, str(response.status_code)).inc()
        HTTP_LATENCY.labels(request.method, path).observe(time.perf_counter() - started)
        return response

    app.include_router(health.router)
    app.include_router(sources.router)
    app.mount("/metrics", prometheus_asgi_app())

    setup_tracing(app)

    @app.get("/", include_in_schema=False)
    async def index() -> dict[str, str]:
        return {"name": settings.app_name, "version": __version__, "docs": "/docs"}

    return app


app = create_app()