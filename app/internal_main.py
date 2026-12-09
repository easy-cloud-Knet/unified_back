"""내부 API 앱 (Core hook/콜백 전용, 포트 8001, 내부망 바인드)."""
from __future__ import annotations

from fastapi import FastAPI

from app.api.errors import install_error_handlers
from app.api.routers import internal
from app.container import Container


def create_internal_app(container: Container | None = None) -> FastAPI:
    if container is None:
        from app.config import Settings
        container = Container.from_settings(Settings())
    app = FastAPI(title="Doddle Internal API", version="0.1.0", docs_url=None, redoc_url=None)
    app.state.container = container
    install_error_handlers(app)
    app.include_router(internal.join_router)
    app.include_router(internal.router)
    return app


def __getattr__(name: str):
    if name == "app":
        globals()["app"] = create_internal_app()
        return globals()["app"]
    raise AttributeError(name)
