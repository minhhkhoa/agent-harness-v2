#//- kiểm thử hợp đồng lõi của step 1.1: context, fail-fast config, api key và http pool
import pytest
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.context import ExecutionContext
from app.core.errors import AppError, ConfigError
from app.core.http_client import BaseToolHttpClient
from app.core.security import verify_client_api_key


def test_execution_context_is_immutable_and_normalized() -> None:
    #//- kiểm tra chuẩn hóa tenant/channel và tính bất biến của execution context
    ctx = ExecutionContext(project_code=" demo ", tenant_id="   ", channel="WEB")
    assert ctx.project_code == "demo"
    assert ctx.tenant_id == "default"
    assert ctx.channel == "web"
    assert ctx.session_id
    assert ctx.trace_id

    with pytest.raises(ValidationError):
        ctx.tenant_id = "loc_01"  # type: ignore[misc]


def test_execution_context_rejects_empty_project_code() -> None:
    #//- chặn project_code rỗng ngay ở tầng schema
    with pytest.raises(ValidationError):
        ExecutionContext(project_code="   ")


def test_settings_fail_fast_when_missing_secrets() -> None:
    #//- đảm bảo require_api_key và require_redis_url báo lỗi rõ khi thiếu biến môi trường
    settings = Settings(api_key=None, redis_url="   ")
    with pytest.raises(ConfigError):
        settings.require_api_key()
    with pytest.raises(ConfigError):
        settings.require_redis_url()


def test_verify_client_api_key_accepts_bearer_and_header_and_denies_invalid() -> None:
    #//- kiểm tra xác thực bearer, x-api-key và từ chối mặc định khi thiếu hoặc sai key
    test_app = FastAPI()

    @test_app.exception_handler(AppError)
    async def _handle_app_error(_request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.code})

    test_app.dependency_overrides[get_settings] = lambda: Settings(api_key="secret-test-key")

    @test_app.get("/protected")
    async def _protected(_key: str = Depends(verify_client_api_key)) -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(test_app)
    assert client.get("/protected").status_code == 401
    assert client.get("/protected", headers={"x-api-key": "wrong"}).status_code == 401
    assert client.get("/protected", headers={"Authorization": "Basic abc"}).status_code == 401
    assert client.get("/protected", headers={"x-api-key": "secret-test-key"}).status_code == 200
    assert (
        client.get("/protected", headers={"Authorization": "Bearer secret-test-key"}).status_code
        == 200
    )


async def test_base_tool_http_client_lifecycle() -> None:
    #//- kiểm tra mở và đóng sạch connection pool của BaseToolHttpClient
    pool = BaseToolHttpClient(timeout_seconds=10.0, max_connections=10)
    assert not pool.is_open
    with pytest.raises(RuntimeError):
        pool.get_client()

    await pool.startup()
    assert pool.is_open
    client = pool.get_client()
    assert not client.is_closed

    await pool.shutdown()
    assert not pool.is_open
    assert client.is_closed
