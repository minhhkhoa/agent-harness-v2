#//- điểm khởi tạo ứng dụng fastapi, quản lý lifespan redis/http pool và gắn router
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app.api.health import router as health_router
from app.api.registry import router as registry_router
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.http_client import BaseToolHttpClient
from app.core.registry import RedisRegistry


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    #//- mở http pool và redis client khi server khởi động, đóng sạch khi tắt
    settings = get_settings()
    http_pool = BaseToolHttpClient()
    await http_pool.startup()
    app.state.http_client = http_pool

    redis_client: Redis | None = None
    if settings.redis_url and settings.redis_url.strip():
        redis_client = Redis.from_url(settings.redis_url.strip(), decode_responses=True)
        app.state.redis = redis_client
        app.state.registry = RedisRegistry(redis_client)
    else:
        app.state.redis = None
        app.state.registry = None

    try:
        yield
    finally:
        if redis_client is not None:
            await redis_client.aclose()
        await http_pool.shutdown()


def create_app() -> FastAPI:
    #//- khởi tạo ứng dụng fastapi dùng chung cho runtime và test
    settings = get_settings()
    app = FastAPI(
        title="Agent Harness v2 — Agent Server",
        version="0.1.0",
        docs_url="/docs" if settings.app_env != "production" else None,
        redoc_url=None,
        lifespan=_lifespan,
    )

    @app.exception_handler(AppError)
    async def _handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        #//- chuẩn hóa định dạng lỗi domain trả về cho client
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.code, "message": exc.message},
        )

    app.include_router(health_router)
    app.include_router(registry_router)
    return app


app = create_app()
