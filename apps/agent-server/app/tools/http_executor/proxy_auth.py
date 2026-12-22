#//- chuẩn ký và verify hmac-sha256 cho http tool mode proxy cùng pass-through token in-memory
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import hmac
import json
import os
import re
import time
from urllib.parse import urlparse

from app.core.config import Settings, get_settings

#//- token người dùng chỉ giữ in-memory theo từng lượt chạy, tuyệt đối không lưu redis hay log
_pass_through_token_var: ContextVar[str | None] = ContextVar(
    "proxy_pass_through_token",
    default=None,
)

_ENV_SEGMENT_RE = re.compile(r"[^A-Z0-9]+")


def get_pass_through_token() -> str | None:
    #//- đọc pass-through token hiện hành trong contextvar của request hiện tại
    raw = _pass_through_token_var.get()
    if not raw:
        return None
    normalized = raw.strip()
    return normalized or None


@contextmanager
def use_pass_through_token(token: str | None) -> Iterator[None]:
    #//- gắn tạm pass-through token trong phạm vi lượt chạy và luôn reset khi thoát
    cleaned = token.strip() if isinstance(token, str) and token.strip() else None
    reset_token = _pass_through_token_var.set(cleaned)
    try:
        yield
    finally:
        _pass_through_token_var.reset(reset_token)


def _normalize_project_env_key(project_code: str) -> str:
    #//- chuẩn hóa project_code thành hậu tố biến môi trường an toàn (vd: my-app -> MY_APP)
    return _ENV_SEGMENT_RE.sub("_", project_code.strip().upper()).strip("_")


def resolve_proxy_signing_secret(
    project_code: str,
    settings: Settings | None = None,
) -> str | None:
    #//- tra cứu signing_secret theo project_code từ env (một nguồn duy nhất để sau này dễ nâng cấp lên vault)
    normalized_project = (project_code or "").strip()
    if not normalized_project:
        return None

    cfg = settings or get_settings()
    raw_map = (cfg.proxy_signing_secrets or "").strip()
    if raw_map:
        try:
            parsed = json.loads(raw_map)
        except json.JSONDecodeError as exc:
            raise ValueError(f"biến môi trường PROXY_SIGNING_SECRETS không phải json hợp lệ: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("biến môi trường PROXY_SIGNING_SECRETS phải là json object")
        candidate = parsed.get(normalized_project)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()

    #//- fallback theo biến môi trường riêng từng dự án: PROXY_SIGNING_SECRET_<PROJECT_CODE>
    env_suffix = _normalize_project_env_key(normalized_project)
    if env_suffix:
        env_value = os.getenv(f"PROXY_SIGNING_SECRET_{env_suffix}", "").strip()
        if env_value:
            return env_value

    return None


def extract_sign_path(url: str) -> str:
    #//- tách phần path chuẩn từ url (không gồm scheme, host hay query string)
    parsed = urlparse(url)
    return parsed.path or "/"


def build_canonical_payload(
    *,
    timestamp: str,
    method: str,
    path: str,
    tenant_id: str,
    body: bytes = b"",
) -> bytes:
    #//- tạo chuỗi byte chuẩn nối bằng ký tự xuống dòng để tránh nhập nhằng ranh giới giữa các trường
    header_part = f"{timestamp.strip()}\n{method.strip().upper()}\n{path or '/'}\n{tenant_id.strip()}\n"
    return header_part.encode("utf-8") + body


def sign_proxy_request(
    *,
    secret: str,
    method: str,
    path: str,
    tenant_id: str,
    body: bytes = b"",
    timestamp: int | str | None = None,
) -> tuple[str, str]:
    #//- ký hmac-sha256 trả về cặp (timestamp_str, hex_signature)
    if not secret or not secret.strip():
        raise ValueError("signing_secret không được rỗng")

    ts_str = str(int(time.time())) if timestamp is None else str(timestamp).strip()
    payload = build_canonical_payload(
        timestamp=ts_str,
        method=method,
        path=path,
        tenant_id=tenant_id,
        body=body,
    )
    signature = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return ts_str, signature


def verify_proxy_signature(
    *,
    secret: str,
    timestamp: str | None,
    signature: str | None,
    method: str,
    path: str,
    tenant_id: str,
    body: bytes = b"",
    max_skew_seconds: int = 300,
    now_ts: int | None = None,
) -> bool:
    #//- kiểm tra hạn giờ chống replay attack và so khớp chữ ký bằng compare_digest hằng thời gian
    if not secret or not timestamp or not signature:
        return False

    ts_clean = timestamp.strip()
    sig_clean = signature.strip().lower()
    if not ts_clean or not sig_clean:
        return False

    try:
        ts_value = int(ts_clean)
    except ValueError:
        return False

    current_ts = int(time.time()) if now_ts is None else int(now_ts)
    if abs(current_ts - ts_value) > max_skew_seconds:
        return False

    _, expected_sig = sign_proxy_request(
        secret=secret,
        method=method,
        path=path,
        tenant_id=tenant_id,
        body=body,
        timestamp=ts_clean,
    )
    return hmac.compare_digest(sig_clean, expected_sig)
