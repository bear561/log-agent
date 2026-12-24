# -*- coding: utf-8 -*-
"""
@File    : src/logagent/api/app.py
@Time    : 2026-12-10
@Author  : Xiong Jie
@Desc    : FastAPI 应用工厂：中间件、指标、路由挂载与应用生命周期
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles

from logagent import __version__
from logagent.api.routes import (
    admin,
    alerts,
    audit,
    catalog,
    chat,
    health,
    im,
    incidents,
    knowledge,
    repos,
    sources,
)
from logagent.config import get_settings
from logagent.observability.logging import configure_logging
from logagent.observability.metrics import (
    HTTP_LATENCY,
    HTTP_REQUESTS,
    prometheus_asgi_app,
)
from logagent.observability.tracing import setup_tracing

_WEB_CONSOLE_DIR = Path(__file__).resolve().parent.parent / "web" / "static"


def create_app() -> FastAPI:
    """创建 FastAPI 应用：配置日志、挂载路由与指标/控制台静态资源。"""
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json)

    app = FastAPI(
        title="logagent",
        version=__version__,
        description="Production-grade log analysis agent",
    )

    # 记录请求量与延迟；异常路径也按 500 计入
    @app.middleware("http")
    async def record_http_metrics(request: Request, call_next) -> Response:
        """按路由记录 HTTP 请求计数与耗时；未捕获异常记为 500 后继续抛出。"""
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
        if request.url.path.startswith("/console"):
            # 控制台静态资源每次重新验证 ETag，避免浏览器长期缓存旧版 app.js/styles.css。
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.include_router(health.router)
    app.include_router(sources.router)
    app.include_router(alerts.router)
    app.include_router(incidents.router)
    app.include_router(knowledge.router)
    app.include_router(admin.router)
    app.include_router(audit.router)
    app.include_router(catalog.router)
    app.include_router(repos.router)
    app.include_router(chat.router)
    app.include_router(im.router)
    app.mount("/metrics", prometheus_asgi_app())
    app.mount(
        "/console",
        StaticFiles(directory=str(_WEB_CONSOLE_DIR), html=True),
        name="console",
    )

    setup_tracing(app)

    @app.get("/", include_in_schema=False)
    async def index() -> dict[str, str]:
        """根路径返回服务基本信息与控制台/文档入口。"""
        return {
            "name": settings.app_name,
            "version": __version__,
            "docs": "/docs",
            "console": "/console/",
        }

    return app


app = create_app()
