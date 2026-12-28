#//- declarative http tool executor hỗ trợ proxy/direct, hmac signing, 403 classifier, circuit breaker và rate limit
import json
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.core.config import Settings, get_settings
from app.core.context import ExecutionContext
from app.core.enums import ToolExecutionMode
from app.core.http_client import BaseToolHttpClient
from app.tools.builtin.ssrf_guard import SSRFBlockedError, validate_public_url
from app.tools.circuit_breaker import BreakerKey, CircuitBreaker, TenantRateLimiter
from app.tools.contract import ToolContract, ToolResult
from app.tools.http_executor.forbidden_classifier import _classify_forbidden_intent
from app.tools.http_executor.proxy_auth import (
    extract_sign_path,
    get_pass_through_token,
    resolve_proxy_signing_secret,
    sign_proxy_request,
)
from app.tools.registry import ToolRegistry

_QUERY_METHODS = {"GET", "DELETE", "HEAD"}
_BODY_METHODS = {"POST", "PUT", "PATCH"}
_INTERNAL_TRACE_HEADERS = {
    "x-tenant-id",
    "x-staff-id",
    "x-session-id",
    "x-tool-call-id",
    "x-timestamp",
    "x-signature",
}


class HttpToolExecutor:
    #//- bộ thực thi http tool theo metadata với cô lập multi-tenant và bảo vệ tải upstream
    def __init__(
        self,
        http_client: BaseToolHttpClient | httpx.AsyncClient | None = None,
        *,
        circuit_breaker: CircuitBreaker | None = None,
        rate_limiter: TenantRateLimiter | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._http_client = http_client
        self._circuit_breaker = circuit_breaker or CircuitBreaker()
        self._rate_limiter = rate_limiter or TenantRateLimiter()
        self._settings = settings

    def _resolve_url(self, contract: ToolContract) -> str:
        #//- dựng url đích hoàn toàn theo metadata của từng tool (cấm fallback url toàn cục giữa các dự án)
        raw_endpoint = (contract.endpoint or "").strip()
        if not raw_endpoint:
            raise ValueError(f"http tool '{contract.name}' thiếu endpoint")

        parsed = urlparse(raw_endpoint)
        if parsed.scheme:
            if parsed.scheme.lower() not in {"http", "https"}:
                raise ValueError(f"endpoint scheme không hợp lệ: {parsed.scheme}")
            return raw_endpoint

        if contract.execution_mode != ToolExecutionMode.PROXY:
            raise ValueError(f"tool mode '{contract.execution_mode}' yêu cầu endpoint url tuyệt đối")

        raw_base_url = contract.metadata.get("base_url")
        base_url = raw_base_url.strip() if isinstance(raw_base_url, str) else ""
        if not base_url:
            raise ValueError(
                f"http tool '{contract.name}' dùng endpoint tương đối nhưng thiếu metadata.base_url"
            )
        parsed_base = urlparse(base_url)
        if parsed_base.scheme.lower() not in {"http", "https"}:
            raise ValueError(f"metadata.base_url scheme không hợp lệ: {parsed_base.scheme}")
        return urljoin(base_url.rstrip("/") + "/", raw_endpoint.lstrip("/"))

    def _build_headers(
        self,
        contract: ToolContract,
        ctx: ExecutionContext,
        tool_call_id: str | None,
        *,
        method: str,
        url: str,
        body_bytes: bytes,
    ) -> dict[str, str]:
        #//- lọc bỏ header truy vết nội bộ và header chữ ký từ metadata (không phân biệt hoa thường)
        pass_through_token = (
            get_pass_through_token() if contract.execution_mode == ToolExecutionMode.PROXY else None
        )
        headers: dict[str, str] = {"Accept": "application/json"}
        raw_extra = contract.metadata.get("headers")
        if isinstance(raw_extra, dict):
            for k, v in raw_extra.items():
                if not isinstance(k, str) or v is None:
                    continue
                lower_key = k.strip().lower()
                if lower_key in _INTERNAL_TRACE_HEADERS:
                    continue
                #//- ưu tiên pass-through token của request hiện tại nếu có ở chế độ proxy
                if pass_through_token and lower_key == "authorization":
                    continue
                headers[k] = str(v)

        #//- chỉ gắn bộ header truy vết, pass-through token và chữ ký hmac khi ở chế độ proxy
        if contract.execution_mode == ToolExecutionMode.PROXY:
            headers["X-Tenant-Id"] = ctx.tenant_id
            headers["x-session-id"] = ctx.session_id
            if ctx.staff_id:
                headers["X-Staff-Id"] = ctx.staff_id
            if tool_call_id:
                headers["x-tool-call-id"] = tool_call_id
            if pass_through_token:
                headers["Authorization"] = f"Bearer {pass_through_token}"

            cfg = self._settings or get_settings()
            secret = resolve_proxy_signing_secret(ctx.project_code, cfg)
            if not secret and cfg.proxy_require_signature:
                raise ValueError(
                    f"project_code '{ctx.project_code}' chưa cấu hình signing_secret cho tool proxy"
                )
            if secret:
                ts_str, signature = sign_proxy_request(
                    secret=secret,
                    method=method,
                    path=extract_sign_path(url),
                    tenant_id=ctx.tenant_id,
                    body=body_bytes,
                )
                headers["X-Timestamp"] = ts_str
                headers["X-Signature"] = signature

        if method in _BODY_METHODS:
            headers.setdefault("Content-Type", "application/json")

        return headers

    def _breaker_key(self, contract: ToolContract, ctx: ExecutionContext) -> BreakerKey:
        #//- khóa cô lập circuit breaker và rate limit theo (project_code, tenant_id, tool_id)
        return (ctx.project_code, ctx.tenant_id, contract.resolved_id)

    def _parse_response_payload(self, response: httpx.Response) -> tuple[Any, str]:
        #//- giải mã json an toàn, fallback về text thô nếu server không trả json
        text = response.text or ""
        try:
            data = response.json()
        except ValueError:
            data = None
        return data, text

    def _serialize_body(self, method: str, args: dict[str, Any]) -> bytes:
        #//- serialize json một lần duy nhất để byte đem ký hmac khớp 100% với byte gửi đi
        if method in _QUERY_METHODS:
            return b""
        return json.dumps(args, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    async def _send_request(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str],
        args: dict[str, Any],
        body_bytes: bytes,
        timeout_seconds: float,
    ) -> httpx.Response:
        #//- tái sử dụng pool async client nếu có để giảm overhead tạo kết nối mới
        kwargs: dict[str, Any] = {
            "method": method,
            "url": url,
            "headers": headers,
            "timeout": timeout_seconds,
        }
        if method in _QUERY_METHODS:
            kwargs["params"] = args
        else:
            kwargs["content"] = body_bytes

        if isinstance(self._http_client, BaseToolHttpClient):
            return await self._http_client.get_client().request(**kwargs)
        if isinstance(self._http_client, httpx.AsyncClient):
            return await self._http_client.request(**kwargs)
        async with httpx.AsyncClient(timeout=timeout_seconds) as temp_client:
            return await temp_client.request(**kwargs)

    async def execute(
        self,
        contract: ToolContract,
        args: dict[str, Any],
        ctx: ExecutionContext,
        tool_call_id: str | None = None,
    ) -> ToolResult:
        #//- kiểm tra rate limit, circuit breaker, gọi http và chuẩn hóa kết quả/lỗi 403/5xx
        started = time.perf_counter()
        key = self._breaker_key(contract, ctx)

        rl_max = contract.metadata.get("rate_limit_max_requests")
        rl_window = contract.metadata.get("rate_limit_window_seconds")
        if not self._rate_limiter.allow(
            key,
            max_requests=int(rl_max) if isinstance(rl_max, (int, float)) else None,
            window_seconds=float(rl_window) if isinstance(rl_window, (int, float)) else None,
        ):
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=f"tool '{contract.name}' vượt giới hạn tần suất gọi cho tenant '{ctx.tenant_id}'",
                error_kind="rate_limited",
                status_code=429,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )

        if not self._circuit_breaker.allow_request(key):
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=f"circuit breaker đang mở cho tool '{contract.name}' ở tenant '{ctx.tenant_id}'",
                error_kind="circuit_open",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )

        try:
            url = self._resolve_url(contract)
            if contract.execution_mode == ToolExecutionMode.DIRECT:
                #//- chặn ssrf khi mode direct gọi tới url bên ngoài do metadata khai báo
                url = await validate_public_url(url)
            method = (contract.method or "POST").strip().upper()
            if method not in (_QUERY_METHODS | _BODY_METHODS):
                raise ValueError(f"http method không được hỗ trợ: {method}")
            body_bytes = self._serialize_body(method, args)
            headers = self._build_headers(
                contract,
                ctx,
                tool_call_id,
                method=method,
                url=url,
                body_bytes=body_bytes,
            )
        except SSRFBlockedError as exc:
            #//- lỗi ssrf xảy ra trước khi gửi http nên chỉ nhả cờ half_open nếu đang thăm dò
            self._circuit_breaker.release_half_open(key)
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=str(exc),
                error_kind="ssrf_blocked",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )
        except ValueError as exc:
            #//- lỗi cấu hình xảy ra trước khi gửi http nên chỉ nhả cờ half_open nếu đang thăm dò
            self._circuit_breaker.release_half_open(key)
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=str(exc),
                error_kind="validation_error",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )

        try:
            response = await self._send_request(
                method=method,
                url=url,
                headers=headers,
                args=args,
                body_bytes=body_bytes,
                timeout_seconds=contract.timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            self._circuit_breaker.record_failure(key)
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=f"timeout khi gọi http tool '{contract.name}': {exc}",
                error_kind="timeout",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )
        except httpx.RequestError as exc:
            self._circuit_breaker.record_failure(key)
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=f"lỗi kết nối khi gọi http tool '{contract.name}': {exc}",
                error_kind="upstream_error",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )

        parsed_json, raw_text = self._parse_response_payload(response)
        latency_ms = round((time.perf_counter() - started) * 1000, 2)

        if 200 <= response.status_code < 300:
            self._circuit_breaker.record_success(key)
            return ToolResult(
                ok=True,
                tool_name=contract.name,
                output=parsed_json if parsed_json is not None else raw_text,
                status_code=response.status_code,
                latency_ms=latency_ms,
                tool_call_id=tool_call_id,
            )

        if response.status_code == 403:
            #//- upstream vẫn phản hồi (lỗi 403 là nghiệp vụ/quyền) nên đóng mạch nếu đang half_open
            if self._circuit_breaker.get_state(key) == "half_open":
                self._circuit_breaker.record_success(key)
            intent = _classify_forbidden_intent(raw_text, parsed_json)
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=raw_text or "forbidden",
                error_kind=intent,
                status_code=403,
                latency_ms=latency_ms,
                tool_call_id=tool_call_id,
            )

        if response.status_code >= 500:
            self._circuit_breaker.record_failure(key)
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=raw_text or f"upstream returned {response.status_code}",
                error_kind="upstream_error",
                status_code=response.status_code,
                latency_ms=latency_ms,
                tool_call_id=tool_call_id,
            )

        #//- các lỗi 4xx khác (400/404/422...) cho thấy upstream vẫn sống -> đóng mạch nếu đang half_open
        if self._circuit_breaker.get_state(key) == "half_open":
            self._circuit_breaker.record_success(key)
        error_kind = "not_found" if response.status_code == 404 else "execution_error"
        if response.status_code in {400, 422}:
            error_kind = "validation_error"
        return ToolResult(
            ok=False,
            tool_name=contract.name,
            error=raw_text or f"http error {response.status_code}",
            error_kind=error_kind,
            status_code=response.status_code,
            latency_ms=latency_ms,
            tool_call_id=tool_call_id,
        )


def register_http_executor(
    registry: ToolRegistry,
    *,
    http_client: BaseToolHttpClient | httpx.AsyncClient | None = None,
    circuit_breaker: CircuitBreaker | None = None,
    rate_limiter: TenantRateLimiter | None = None,
    settings: Settings | None = None,
) -> HttpToolExecutor:
    #//- đăng ký http executor cho source='http' trong ToolRegistry
    executor = HttpToolExecutor(
        http_client=http_client,
        circuit_breaker=circuit_breaker,
        rate_limiter=rate_limiter,
        settings=settings,
    )
    registry.register_executor("http", executor)
    return executor
