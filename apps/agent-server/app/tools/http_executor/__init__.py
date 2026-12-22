#//- export http tool executor, phân loại lỗi 403 và chuẩn xác thực proxy hmac (slice 4 & 4.5)
from app.tools.http_executor.executor import HttpToolExecutor, register_http_executor
from app.tools.http_executor.forbidden_classifier import _classify_forbidden_intent
from app.tools.http_executor.proxy_auth import (
    build_canonical_payload,
    extract_sign_path,
    get_pass_through_token,
    resolve_proxy_signing_secret,
    sign_proxy_request,
    use_pass_through_token,
    verify_proxy_signature,
)

__all__ = [
    "HttpToolExecutor",
    "register_http_executor",
    "_classify_forbidden_intent",
    "build_canonical_payload",
    "extract_sign_path",
    "get_pass_through_token",
    "resolve_proxy_signing_secret",
    "sign_proxy_request",
    "use_pass_through_token",
    "verify_proxy_signature",
]
