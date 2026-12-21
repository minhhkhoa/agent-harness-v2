from fastapi import FastAPI

from app.api.health import router as health_router
from app.core.config import get_settings


def create_app() -> FastAPI:
    #//- khởi tạo ứng dụng fastapi dùng chung cho runtime và test
    settings = get_settings()
    app = FastAPI(
        title="Agent Harness v2 — Agent Server",
        version="0.1.0",
        docs_url="/docs" if settings.app_env != "production" else None,
        redoc_url=None,
    )
    app.include_router(health_router)
    return app


app = create_app()
