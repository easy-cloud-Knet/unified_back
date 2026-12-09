"""외부 API 앱 (FE용, 포트 8000)."""
from __future__ import annotations

import logging
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.responses import Response

from app.api.errors import install_error_handlers
from app.api.routers import admin, misc, users, vms
from app.container import Container

REQUEST_COUNT = Counter("http_requests_total", "Total HTTP Requests", ["method", "endpoint"])
REQUEST_LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ["endpoint"])


def create_app(container: Container | None = None) -> FastAPI:
    if container is None:
        from app.config import Settings
        container = Container.from_settings(Settings())
        container.register_cores()
    logging.basicConfig(level=logging.INFO)
    app = FastAPI(title="Doddle Unified Backend", version="0.1.0")
    app.state.container = container
    app.add_middleware(CORSMiddleware, allow_origins=container.settings.cors_origin_list, allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def metrics_middleware(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        REQUEST_COUNT.labels(request.method, path).inc()
        REQUEST_LATENCY.labels(path).observe(time.perf_counter() - start)
        return response

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    install_error_handlers(app)
    app.include_router(users.router, prefix="/api/users", tags=["users"])
    app.include_router(vms.router, prefix="/api/vm", tags=["vm"])
    app.include_router(misc.router)
    app.include_router(admin.router)
    return app


def __getattr__(name: str):
    # `uvicorn app.main:app` 실행 시에만 실제 설정으로 앱을 만든다 (import 시 부작용 방지).
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
