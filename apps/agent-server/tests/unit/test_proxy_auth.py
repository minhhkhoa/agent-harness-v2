#//- unit test nghiệm thu cho slice 4.5 (hmac-sha256 per project và pass-through token in-memory)
import ipaddress
import json
import logging
from unittest.mock import patch

import httpx
import pytest

from app.core.config import Settings
from app.core.context import ExecutionContext
from app.tools import ToolContract, ToolRegistry
from app.tools.http_executor import (
    get_pass_through_token,
    register_http_executor,
    resolve_proxy_signing_secret,
    sign_proxy_request,
    use_pass_through_token,
    verify_proxy_signature,
)


def _make_ctx(project_code: str = "demo", tenant_id: str = "loc_01") -> ExecutionContext:
    #//- tạo execution context mẫu cho test slice 4.5
    return ExecutionContext(
        project_code=project_code,
        tenant_id=tenant_id,
        staff_id="staff_07",
        session_id="sess_45",
    )


def _make_tool(
    name: str = "create_order",
    *,
    mode: str = "proxy",
    endpoint: str = "/api/orders",
    method: str = "POST",
    metadata: dict[str, object] | None = None,
) -> ToolContract:
    #//- tạo tool contract http mẫu
    meta = dict(metadata or {})
    if mode == "proxy" and "base_url" not in meta:
        meta["base_url"] = "http://client-api.local:5000"
    return ToolContract(
        name=name,
        description="tool test hmac proxy",
        access_level="read",
        source="http",
        execution_mode=mode,  # type: ignore[arg-type]
        project_code="demo",
        tenant_id="default",
        endpoint=endpoint,
        method=method,
        metadata=meta,
    )


def test_resolve_secret_from_json_map_and_env_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    #//- đọc secret đúng theo project_code từ PROXY_SIGNING_SECRETS và fallback biến môi trường riêng
    settings = Settings(
        proxy_signing_secrets=json.dumps({"demo": "secret_demo_123", "erp": "secret_erp_456"}),
    )
    assert resolve_proxy_signing_secret("demo", settings) == "secret_demo_123"
    assert resolve_proxy_signing_secret("erp", settings) == "secret_erp_456"
    assert resolve_proxy_signing_secret("other", settings) is None

    monkeypatch.setenv("PROXY_SIGNING_SECRET_MY_APP", "secret_my_app_789")
    assert resolve_proxy_signing_secret("my-app", settings) == "secret_my_app_789"


def test_resolve_secret_rejects_invalid_json_map() -> None:
    #//- fail-fast nếu PROXY_SIGNING_SECRETS không phải json object hợp lệ
    settings = Settings(proxy_signing_secrets="{invalid-json")
    with pytest.raises(ValueError, match="không phải json hợp lệ"):
        resolve_proxy_signing_secret("demo", settings)


def test_verify_proxy_signature_rejects_expired_and_tampered() -> None:
    #//- verify từ chối chữ ký sai, sai tenant, sai body hoặc timestamp quá hạn
    secret = "super_secret_key"
    body = b'{"note":"xin chao"}'
    ts_str, sig = sign_proxy_request(
        secret=secret,
        method="POST",
        path="/api/orders",
        tenant_id="loc_01",
        body=body,
        timestamp=1_700_000_000,
    )

    assert verify_proxy_signature(
        secret=secret,
        timestamp=ts_str,
        signature=sig,
        method="POST",
        path="/api/orders",
        tenant_id="loc_01",
        body=body,
        max_skew_seconds=300,
        now_ts=1_700_000_120,
    )
    #//- quá hạn timestamp (> 300s) -> từ chối chống replay attack
    assert not verify_proxy_signature(
        secret=secret,
        timestamp=ts_str,
        signature=sig,
        method="POST",
        path="/api/orders",
        tenant_id="loc_01",
        body=body,
        max_skew_seconds=300,
        now_ts=1_700_000_301,
    )
    #//- đổi tenant_id -> chữ ký không khớp
    assert not verify_proxy_signature(
        secret=secret,
        timestamp=ts_str,
        signature=sig,
        method="POST",
        path="/api/orders",
        tenant_id="loc_02",
        body=body,
        now_ts=1_700_000_000,
    )
    #//- đổi body -> chữ ký không khớp
    assert not verify_proxy_signature(
        secret=secret,
        timestamp=ts_str,
        signature=sig,
        method="POST",
        path="/api/orders",
        tenant_id="loc_01",
        body=b'{"note":"da bi sua"}',
        now_ts=1_700_000_000,
    )
    #//- sai secret -> chữ ký không khớp
    assert not verify_proxy_signature(
        secret="wrong_secret",
        timestamp=ts_str,
        signature=sig,
        method="POST",
        path="/api/orders",
        tenant_id="loc_01",
        body=body,
        now_ts=1_700_000_000,
    )


async def test_proxy_post_unicode_body_signature_matches_mock_server() -> None:
    #//- byte body gửi đi (có unicode tiếng việt) khớp 100% với chữ ký hmac tại mock server
    secret = "demo_hmac_secret"
    settings = Settings(proxy_signing_secrets=json.dumps({"demo": secret}))
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = request.content
        captured["path"] = request.url.path
        captured["method"] = request.method
        ok = verify_proxy_signature(
            secret=secret,
            timestamp=request.headers.get("x-timestamp"),
            signature=request.headers.get("x-signature"),
            method=request.method,
            path=request.url.path,
            tenant_id=request.headers.get("x-tenant-id", ""),
            body=request.content,
            max_skew_seconds=300,
        )
        return httpx.Response(200 if ok else 401, json={"verified": ok})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(registry, http_client=client, settings=settings)
        registry.register_tool(_make_tool(method="POST", endpoint="/api/orders"))

        res = await registry.execute(
            "create_order",
            {"item": "Cà phê sữa đá", "qty": 2},
            _make_ctx(project_code="demo", tenant_id="loc_01"),
            tool_call_id="tc_hmac_1",
        )

    assert res.ok is True
    assert res.output == {"verified": True}
    raw_body = captured["body"]
    assert isinstance(raw_body, bytes)
    assert "Cà phê sữa đá".encode("utf-8") in raw_body


async def test_proxy_get_with_query_params_signature_matches_mock_server() -> None:
    #//- request get có query params ký trên path và body rỗng khớp 100%
    secret = "demo_get_secret"
    settings = Settings(proxy_signing_secrets=json.dumps({"demo": secret}))

    def handler(request: httpx.Request) -> httpx.Response:
        ok = verify_proxy_signature(
            secret=secret,
            timestamp=request.headers.get("x-timestamp"),
            signature=request.headers.get("x-signature"),
            method=request.method,
            path=request.url.path,
            tenant_id=request.headers.get("x-tenant-id", ""),
            body=request.content,
            max_skew_seconds=300,
        )
        return httpx.Response(200 if ok else 401, json={"verified": ok})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(registry, http_client=client, settings=settings)
        registry.register_tool(_make_tool(name="list_orders", method="GET", endpoint="/api/orders"))

        res = await registry.execute(
            "list_orders",
            {"status": "open", "limit": 10},
            _make_ctx(project_code="demo", tenant_id="loc_01"),
        )

    assert res.ok is True
    assert res.output == {"verified": True}


async def test_proxy_require_signature_fails_fast_when_secret_missing() -> None:
    #//- bật proxy_require_signature mà project thiếu secret thì chặn ngay không gửi http
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"ok": True})

    settings = Settings(proxy_signing_secrets=None, proxy_require_signature=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(registry, http_client=client, settings=settings)
        tool = _make_tool().model_copy(update={"project_code": "no_secret"})
        registry.register_tool(tool)

        res = await registry.execute("create_order", {"x": 1}, _make_ctx(project_code="no_secret"))

    assert called is False
    assert res.ok is False
    assert res.error_kind == "validation_error"


async def test_proxy_filters_spoofed_signature_headers_from_metadata() -> None:
    #//- metadata.headers không thể giả mạo X-Timestamp hoặc X-Signature
    secret = "real_secret"
    settings = Settings(proxy_signing_secrets=json.dumps({"demo": secret}))
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(registry, http_client=client, settings=settings)
        registry.register_tool(
            _make_tool(
                metadata={
                    "base_url": "http://client-api.local:5000",
                    "headers": {
                        "X-Timestamp": "12345",
                        "x-signature": "fake_sig",
                    },
                }
            )
        )

        res = await registry.execute("create_order", {"a": 1}, _make_ctx())

    assert res.ok is True
    assert seen_headers["x-timestamp"] != "12345"
    assert seen_headers["x-signature"] != "fake_sig"


async def test_pass_through_token_only_attached_to_proxy_and_never_leaked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    #//- pass-through token chỉ gắn ở proxy, không rò sang direct, không nằm trong ExecutionContext hay log
    secret_token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.user_secret_token"
    proxy_headers: dict[str, str] = {}
    direct_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if "client-api.local" in str(request.url):
            proxy_headers.update(dict(request.headers))
        else:
            direct_headers.update(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    ctx = _make_ctx()
    assert secret_token not in json.dumps(ctx.model_dump())

    with caplog.at_level(logging.DEBUG):
        with patch(
            "app.tools.builtin.ssrf_guard._resolve_host_ips",
            return_value=[ipaddress.ip_address("93.184.216.34")],
        ):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                registry = ToolRegistry()
                register_http_executor(registry, http_client=client, settings=Settings())
                registry.register_tool(
                    _make_tool(
                        name="proxy_call",
                        mode="proxy",
                        endpoint="/api/me",
                        method="GET",
                        metadata={
                            "base_url": "http://client-api.local:5000",
                            "headers": {"Authorization": "Bearer static_meta_token"},
                        },
                    )
                )
                registry.register_tool(
                    _make_tool(
                        name="direct_call",
                        mode="direct",
                        endpoint="https://external.example.com/data",
                        method="GET",
                    )
                )

                with use_pass_through_token(secret_token):
                    res_proxy = await registry.execute("proxy_call", {}, ctx)
                    res_direct = await registry.execute("direct_call", {}, ctx)

    assert res_proxy.ok is True
    assert res_direct.ok is True
    assert proxy_headers.get("authorization") == f"Bearer {secret_token}"
    assert "authorization" not in direct_headers
    assert get_pass_through_token() is None
    assert secret_token not in caplog.text
