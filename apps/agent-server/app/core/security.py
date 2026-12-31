#//- xác thực api key chiều gọi vào (admin key + per-project key) theo nguyên tắc default-deny
from dataclasses import dataclass
import hmac
import json
import logging
import os
import re

from fastapi import Depends, Header, Request

from app.core.config import Settings, get_settings
from app.core.errors import AuthError, ConfigError, ForbiddenError

logger = logging.getLogger(__name__)

_ENV_SEGMENT_RE = re.compile(r"[^A-Z0-9]+")
_CLIENT_API_KEY_ENV_PREFIX = "CLIENT_API_KEY_"
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


@dataclass(frozen=True)
class AuthPrincipal:
    #//- thông tin định danh và phạm vi project được phép sau khi xác thực api key chiều gọi vào
    is_admin: bool
    allowed_projects: frozenset[str] = frozenset()
    allowed_env_suffixes: frozenset[str] = frozenset()

    def can_access(self, project_code: str) -> bool:
        #//- kiểm tra khóa hiện tại có quyền thao tác trên project_code mục tiêu hay không
        if self.is_admin:
            return True
        cleaned = (project_code or "").strip()
        if not cleaned:
            return False
        if cleaned in self.allowed_projects:
            return True
        suffix = _normalize_project_env_key(cleaned)
        return bool(suffix and suffix in self.allowed_env_suffixes)


def _normalize_project_env_key(project_code: str) -> str:
    #//- chuẩn hóa project_code thành hậu tố biến môi trường an toàn (vd: my-app -> MY_APP)
    return _ENV_SEGMENT_RE.sub("_", project_code.strip().upper()).strip("_")


def _extract_bearer_token(authorization: str | None) -> str | None:
    #//- tách token từ header authorization dạng bearer
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def resolve_client_api_keys(settings: Settings) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    #//- đọc bản đồ api key theo từng project từ CLIENT_API_KEYS (json) và biến env CLIENT_API_KEY_<PROJECT_CODE>
    project_keys: dict[str, list[str]] = {}
    env_suffix_keys: dict[str, list[str]] = {}

    raw_map = (settings.client_api_keys or "").strip()
    if raw_map:
        try:
            parsed = json.loads(raw_map)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"invalid JSON in CLIENT_API_KEYS: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ConfigError("CLIENT_API_KEYS must be a JSON object mapping project_code to key(s)")

        for raw_project, raw_value in parsed.items():
            project = str(raw_project).strip()
            if not project:
                continue
            keys: list[str] = []
            if isinstance(raw_value, str):
                cleaned = raw_value.strip()
                if cleaned:
                    keys.append(cleaned)
            elif isinstance(raw_value, list):
                for item in raw_value:
                    if not isinstance(item, str):
                        raise ConfigError(f"CLIENT_API_KEYS['{project}'] list items must be strings")
                    cleaned = item.strip()
                    if cleaned:
                        keys.append(cleaned)
            else:
                raise ConfigError(f"CLIENT_API_KEYS['{project}'] must be a string or list of strings")
            if keys:
                project_keys.setdefault(project, []).extend(keys)

    #//- đọc fallback theo biến môi trường riêng từng dự án: CLIENT_API_KEY_<PROJECT_CODE>
    for env_name, env_val in os.environ.items():
        if not env_name.startswith(_CLIENT_API_KEY_ENV_PREFIX):
            continue
        suffix = _normalize_project_env_key(env_name[len(_CLIENT_API_KEY_ENV_PREFIX) :])
        cleaned = (env_val or "").strip()
        if suffix and cleaned:
            env_suffix_keys.setdefault(suffix, []).append(cleaned)

    return project_keys, env_suffix_keys


async def _extract_request_project_code(request: Request) -> str | None:
    #//- trích xuất project_code từ path, query, json body hoặc header x-project-code theo đúng thứ tự ưu tiên của router
    raw_path = request.path_params.get("project_code")
    if isinstance(raw_path, str) and raw_path.strip():
        return raw_path.strip()

    raw_query = request.query_params.get("project_code")
    if isinstance(raw_query, str) and raw_query.strip():
        return raw_query.strip()

    if request.method.upper() in _BODY_METHODS:
        body_bytes = await request.body()
        if body_bytes:
            try:
                parsed = json.loads(body_bytes)
                if isinstance(parsed, dict):
                    raw_body_project = parsed.get("project_code")
                    if isinstance(raw_body_project, str) and raw_body_project.strip():
                        return raw_body_project.strip()
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass

    raw_header = request.headers.get("x-project-code")
    if isinstance(raw_header, str) and raw_header.strip():
        return raw_header.strip()

    return None


def _warn_if_reuses_proxy_secret(
    project_code: str,
    provided_key: str,
    settings: Settings,
) -> None:
    #//- cảnh báo nếu api key chiều gọi vào đang dùng trùng với PROXY_SIGNING_SECRET chiều gọi ra của cùng dự án
    from app.tools.http_executor.proxy_auth import resolve_proxy_signing_secret

    try:
        proxy_secret = resolve_proxy_signing_secret(project_code, settings=settings)
    except ValueError:
        return
    if proxy_secret and hmac.compare_digest(provided_key, proxy_secret):
        logger.warning(
            "[security_warning] project=%s inbound client api key matches PROXY_SIGNING_SECRET; "
            "separate inbound and outbound secrets to isolate blast radius",
            project_code,
        )


async def verify_client_api_key(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="x-api-key"),
    settings: Settings = Depends(get_settings),
) -> str:
    #//- xác thực api key chiều gọi vào (admin key hoặc per-project key) và khóa cứng phạm vi project_code
    admin_key = (settings.api_key or "").strip()
    project_keys, env_suffix_keys = resolve_client_api_keys(settings)

    #//- fail-fast nếu server chưa cấu hình bất kỳ khóa gọi vào nào
    if not admin_key and not project_keys and not env_suffix_keys:
        raise ConfigError("missing required environment variable: API_KEY or CLIENT_API_KEYS")

    provided_key = _extract_bearer_token(authorization) or (x_api_key.strip() if x_api_key else None)
    if not provided_key:
        raise AuthError("invalid or missing api key")

    principal: AuthPrincipal | None = None
    if admin_key and hmac.compare_digest(provided_key, admin_key):
        principal = AuthPrincipal(is_admin=True)
    else:
        matched_projects = frozenset(
            project
            for project, keys in project_keys.items()
            if any(hmac.compare_digest(provided_key, candidate) for candidate in keys)
        )
        matched_suffixes = frozenset(
            suffix
            for suffix, keys in env_suffix_keys.items()
            if any(hmac.compare_digest(provided_key, candidate) for candidate in keys)
        )
        if matched_projects or matched_suffixes:
            principal = AuthPrincipal(
                is_admin=False,
                allowed_projects=matched_projects,
                allowed_env_suffixes=matched_suffixes,
            )

    if principal is None:
        raise AuthError("invalid or missing api key")

    request.state.auth_principal = principal

    if not principal.is_admin:
        target_project = await _extract_request_project_code(request)
        if target_project is not None:
            if not principal.can_access(target_project):
                raise ForbiddenError(f"api key is not authorized for project '{target_project}'")
            _warn_if_reuses_proxy_secret(target_project, provided_key, settings)

    return provided_key
