#//- khai báo endpoint GET /health kiểm tra trạng thái sống của agent-server
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.config import get_settings

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    #//- chỉ trả thông tin trạng thái cơ bản, tuyệt đối không lộ host/port db hay redis
    status: Literal["ok"]
    service: str
    environment: str


@router.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    #//- kiểm tra trạng thái sống của agent-server
    settings = get_settings()
    return HealthResponse(
        status="ok",
        service=settings.service_name,
        environment=settings.app_env,
    )
