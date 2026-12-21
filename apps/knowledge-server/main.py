import sys
from pathlib import Path

#//- tự động thêm thư mục hiện tại vào sys.path nếu chạy trực tiếp
_current_dir = Path(__file__).resolve().parent
if str(_current_dir) not in sys.path:
    sys.path.insert(0, str(_current_dir))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from core.config import settings
from api.v1.router import api_v1_router, api_v1_compat_router

#//- khởi tạo ứng dụng fastapi cho knowledge-server
app = FastAPI(
    title="Knowledge Server Microservice",
    version="1.0.0",
    description="Knowledge parsing, document normalization and RAG indexing engine.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

#//- gắn router api v1 chuẩn và router tương thích ngược
app.include_router(api_v1_router)
app.include_router(api_v1_compat_router)

#//- kiểm tra trạng thái hoạt động của knowledge-server
@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "knowledge_server",
        "port": settings.PORT,
        "mysql_host": settings.MYSQL_HOST,
        "mysql_port": settings.MYSQL_PORT,
        "mysql_database": settings.MYSQL_DATABASE,
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=settings.HOST, port=settings.PORT, reload=True)
