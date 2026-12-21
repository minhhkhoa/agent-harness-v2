#//- xác thực api key cho toàn bộ endpoint nội bộ theo nguyên tắc default-deny
import hmac

from fastapi import Depends, Header

from app.core.config import Settings, get_settings
from app.core.errors import AuthError


def _extract_bearer_token(authorization: str | None) -> str | None:
    #//- tách token từ header authorization dạng bearer
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def verify_client_api_key(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
    settings: Settings = Depends(get_settings),
) -> str:
    #//- fail-fast nếu server chưa cấu hình api_key
    expected_key = settings.require_api_key()
    provided_key = _extract_bearer_token(authorization) or (x_api_key.strip() if x_api_key else None)

    if not provided_key or not hmac.compare_digest(provided_key, expected_key):
        raise AuthError("invalid or missing api key")
    return provided_key
