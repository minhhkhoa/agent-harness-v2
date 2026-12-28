#//- định tuyến api v1 duy nhất cho knowledge-server
from fastapi import APIRouter
from api.v1.upload import router as upload_router
from api.v1.documents import router as documents_router

api_v1_router = APIRouter(prefix="/api/v1/knowledge", tags=["Knowledge"])

#//- đăng ký các router thành phần vào router chính v1
api_v1_router.include_router(upload_router)
api_v1_router.include_router(documents_router)
