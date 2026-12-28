import logging
import secrets
from typing import Optional
from fastapi import Request, HTTPException, status, Security
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader
from core.config import settings

logger = logging.getLogger("knowledge_server.core.security")

bearer_scheme = HTTPBearer(auto_error=False)
api_key_header_scheme = APIKeyHeader(name="x-api-key", auto_error=False)

def extract_api_key(
    request: Request,
    bearer_creds: Optional[HTTPAuthorizationCredentials] = None,
    header_key: Optional[str] = None,
) -> Optional[str]:
    #//- trích xuất api key từ bearer header hoặc x-api-key
    if bearer_creds and hasattr(bearer_creds, "credentials") and bearer_creds.credentials:
        return bearer_creds.credentials.strip()

    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:].strip()

    if header_key and isinstance(header_key, str):
        return header_key.strip()
    if "x-api-key" in request.headers:
        return request.headers["x-api-key"].strip()

    if hasattr(request, "query_params"):
        query_key = request.query_params.get("api_key")
        if query_key:
            return query_key.strip()

    return None


async def verify_client_api_key(
    request: Request,
    bearer_creds: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
    header_key: Optional[str] = Security(api_key_header_scheme),
) -> str:
    #//- xác thực quyền truy cập api bằng api key hệ thống
    if not settings.AUTH_ENABLED:
        return "dev_mode_unauthenticated"

    key = extract_api_key(request, bearer_creds, header_key)
    if not key:
        logger.warning(f"[SECURITY] Từ chối truy cập endpoint '{request.url.path}': Thiếu API Key.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Yêu cầu cung cấp API Key qua header 'Authorization: Bearer <key>' hoặc 'x-api-key: <key>'.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not settings.API_KEY or not secrets.compare_digest(key, settings.API_KEY):
        logger.warning(f"[SECURITY] Từ chối truy cập endpoint '{request.url.path}': API Key không chính xác.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: API Key không chính xác hoặc không có quyền truy cập.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return key
