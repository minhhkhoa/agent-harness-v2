#//- điểm khởi chạy chính của dịch vụ knowledge-server microservice
import sys
from contextlib import asynccontextmanager
from pathlib import Path

#//- tự động thêm thư mục hiện tại vào sys.path nếu chạy trực tiếp
_current_dir = Path(__file__).resolve().parent
if str(_current_dir) not in sys.path:
    sys.path.insert(0, str(_current_dir))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from core.config import settings
from api.v1.router import api_v1_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    #//- kiểm tra các biến môi trường bảo mật bắt buộc trước khi nhận request
    settings.validate_required_secrets()
    yield


#//- khởi tạo ứng dụng fastapi cho knowledge-server
app = FastAPI(
    title="Knowledge Server Microservice",
    version="1.0.0",
    description="Knowledge parsing, document normalization and RAG indexing engine.",
    lifespan=lifespan,
)

#//- chỉ bật cors theo danh sách origin cấu hình tường minh, tránh wildcard kèm credentials
_cors_origins = settings.cors_origins_list()
if _cors_origins:
    _allow_wildcard = "*" in _cors_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=not _allow_wildcard,
        allow_methods=["*"],
        allow_headers=["*"],
    )

#//- gắn duy nhất router api v1 chuẩn, không giữ router tương thích ngược
app.include_router(api_v1_router)


#//- kiểm tra trạng thái hoạt động của knowledge-server (không lộ thông tin hạ tầng db)
@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "knowledge_server",
        "port": settings.PORT,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=settings.HOST, port=settings.PORT, reload=True)
