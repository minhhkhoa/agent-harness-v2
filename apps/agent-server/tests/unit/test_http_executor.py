#//- unit test nghiệm thu cho slice 4b (http executor, 403 classifier, circuit breaker, rate limit)
import ipaddress
from unittest.mock import patch

import httpx
import pytest

from app.core.context import ExecutionContext
from app.tools import ToolContract, ToolRegistry
from app.tools.circuit_breaker import CircuitBreaker, TenantRateLimiter
from app.tools.http_executor import _classify_forbidden_intent, register_http_executor


class _FakeClock:
    #//- đồng hồ giả lập để test cooldown circuit breaker và cửa sổ rate limit tức thời
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_ctx(tenant_id: str = "loc_01", staff_id: str | None = "staff_99") -> ExecutionContext:
    #//- tạo execution context mẫu cho test http executor
    return ExecutionContext(
        project_code="demo",
        tenant_id=tenant_id,
        staff_id=staff_id,
        session_id="sess_4b",
    )


def _make_http_tool(
    name: str = "sync_order",
    *,
    mode: str = "proxy",
    endpoint: str = "/api/orders",
    method: str = "POST",
    metadata: dict[str, object] | None = None,
) -> ToolContract:
    #//- tạo tool contract http mẫu
    return ToolContract(
        name=name,
        description="tool http test",
        access_level="read",
        source="http",
        execution_mode=mode,  # type: ignore[arg-type]
        project_code="demo",
        tenant_id="default",
        endpoint=endpoint,
        method=method,
        metadata=dict(metadata or {}),
    )


async def test_proxy_mode_sends_required_headers_and_resolves_metadata_base_url() -> None:
    #//- kiểm tra mode proxy ghép url từ metadata.base_url của tool và đính đủ 4 header chuẩn
    captured: dict[str, str] = {}
    captured_url = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_url
        captured_url = str(request.url)
        captured.update(dict(request.headers))
        return httpx.Response(200, json={"ok": True, "id": 123})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(registry, http_client=client)
        registry.register_tool(
            _make_http_tool(
                mode="proxy",
                endpoint="/api/orders",
                metadata={"base_url": "http://project-a.local:4001"},
            )
        )

        res = await registry.execute(
            "sync_order",
            {"item": "coffee"},
            _make_ctx(tenant_id="loc_01", staff_id="staff_42"),
            tool_call_id="tc_001",
        )

    assert res.ok is True
    assert res.output == {"ok": True, "id": 123}
    assert captured_url == "http://project-a.local:4001/api/orders"
    assert captured["x-tenant-id"] == "loc_01"
    assert captured["x-staff-id"] == "staff_42"
    assert captured["x-session-id"] == "sess_4b"
    assert captured["x-tool-call-id"] == "tc_001"


async def test_proxy_mode_rejects_relative_endpoint_without_metadata_base_url() -> None:
    #//- cấm fallback url toàn cục khi tool dùng path tương đối nhưng thiếu metadata.base_url
    registry = ToolRegistry()
    register_http_executor(registry)
    registry.register_tool(_make_http_tool(mode="proxy", endpoint="/api/orders"))

    res = await registry.execute("sync_order", {}, _make_ctx())
    assert res.ok is False
    assert res.error_kind == "validation_error"


async def test_direct_mode_does_not_leak_internal_headers() -> None:
    #//- mode direct không được đính header nội bộ sang domain bên ngoài
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(dict(request.headers))
        return httpx.Response(200, json={"external": "ok"})

    with patch(
        "app.tools.builtin.ssrf_guard._resolve_host_ips",
        return_value=[ipaddress.ip_address("93.184.216.34")],
    ):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            registry = ToolRegistry()
            register_http_executor(registry, http_client=client)
            registry.register_tool(
                _make_http_tool(
                    name="ext_lookup",
                    mode="direct",
                    endpoint="https://partner.example.com/v1/lookup",
                    method="GET",
                    metadata={"headers": {"x-tenant-id": "spoofed", "x-staff-id": "spoofed"}},
                )
            )

            res = await registry.execute(
                "ext_lookup",
                {"q": "abc"},
                _make_ctx(tenant_id="loc_01", staff_id="staff_42"),
                tool_call_id="tc_999",
            )

    assert res.ok is True
    assert "x-tenant-id" not in captured
    assert "x-staff-id" not in captured
    assert "x-session-id" not in captured
    assert "x-tool-call-id" not in captured


def test_forbidden_intent_classifier_distinguishes_two_scenarios() -> None:
    #//- phân biệt rõ 2 kịch bản 403 và mặc định fallback về forbidden_permission
    assert _classify_forbidden_intent("missing role permission for this tenant") == "forbidden_permission"
    assert _classify_forbidden_intent("", {"error": "quota limit exceeded by policy"}) == "forbidden_policy"
    assert _classify_forbidden_intent("thao tác bị khóa do chính sách hạn mức") == "forbidden_policy"
    assert _classify_forbidden_intent("") == "forbidden_permission"


async def test_http_executor_maps_403_and_does_not_trip_circuit_breaker() -> None:
    #//- 2 kịch bản 403 qua executor trả đúng error_kind và không mở mạch upstream
    responses = [
        httpx.Response(403, json={"message": "user role lacks permission"}),
        httpx.Response(403, json={"message": "blocked by business policy quota"}),
    ]
    idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal idx
        resp = responses[idx]
        idx += 1
        return resp

    breaker = CircuitBreaker(failure_threshold=2, window_seconds=30.0, cooldown_seconds=30.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(
            registry,
            http_client=client,
            circuit_breaker=breaker,
        )
        registry.register_tool(_make_http_tool(endpoint="http://backend.local:4001/api/orders"))
        ctx = _make_ctx()

        r1 = await registry.execute("sync_order", {}, ctx)
        r2 = await registry.execute("sync_order", {}, ctx)

    assert r1.ok is False and r1.error_kind == "forbidden_permission" and r1.status_code == 403
    assert r2.ok is False and r2.error_kind == "forbidden_policy" and r2.status_code == 403
    assert breaker.get_state(("demo", "loc_01", "sync_order")) == "closed"


async def test_circuit_breaker_opens_half_opens_and_isolates_tenants() -> None:
    #//- lỗi 500 liên tiếp mở mạch ở loc_01 nhưng không ảnh hưởng loc_02; hết cooldown tự hồi phục
    clock = _FakeClock()
    breaker = CircuitBreaker(
        failure_threshold=2,
        window_seconds=30.0,
        cooldown_seconds=15.0,
        clock=clock,
    )
    should_fail = True

    def handler(request: httpx.Request) -> httpx.Response:
        if should_fail and request.headers.get("x-tenant-id") == "loc_01":
            return httpx.Response(500, text="server error")
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(
            registry,
            http_client=client,
            circuit_breaker=breaker,
        )
        registry.register_tool(_make_http_tool(endpoint="http://backend.local:4001/api/orders"))
        ctx_1 = _make_ctx(tenant_id="loc_01")
        ctx_2 = _make_ctx(tenant_id="loc_02")

        assert (await registry.execute("sync_order", {}, ctx_1)).error_kind == "upstream_error"
        assert (await registry.execute("sync_order", {}, ctx_1)).error_kind == "upstream_error"

        #//- mạch của loc_01 đã mở (fail-fast)
        open_res = await registry.execute("sync_order", {}, ctx_1)
        assert open_res.ok is False and open_res.error_kind == "circuit_open"

        #//- loc_02 vẫn gọi bình thường
        other_res = await registry.execute("sync_order", {}, ctx_2)
        assert other_res.ok is True

        #//- qua cooldown -> half_open thăm dò thành công -> closed
        clock.advance(16.0)
        should_fail = False
        recover_res = await registry.execute("sync_order", {}, ctx_1)
        assert recover_res.ok is True
        assert breaker.get_state(("demo", "loc_01", "sync_order")) == "closed"


async def test_rate_limiter_enforces_per_tenant_quota() -> None:
    #//- rate limit cô lập theo tenant_id (loc_01 bị chặn không ảnh hưởng loc_02)
    clock = _FakeClock()
    limiter = TenantRateLimiter(default_max_requests=2, default_window_seconds=60.0, clock=clock)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(
            registry,
            http_client=client,
            rate_limiter=limiter,
        )
        registry.register_tool(_make_http_tool(endpoint="http://backend.local:4001/api/orders"))
        ctx_1 = _make_ctx(tenant_id="loc_01")
        ctx_2 = _make_ctx(tenant_id="loc_02")

        assert (await registry.execute("sync_order", {}, ctx_1)).ok is True
        assert (await registry.execute("sync_order", {}, ctx_1)).ok is True
        blocked = await registry.execute("sync_order", {}, ctx_1)
        assert blocked.ok is False and blocked.error_kind == "rate_limited" and blocked.status_code == 429

        #//- loc_02 có hạn mức riêng
        assert (await registry.execute("sync_order", {}, ctx_2)).ok is True

        #//- hết cửa sổ trượt -> loc_01 gọi lại bình thường
        clock.advance(61.0)
        assert (await registry.execute("sync_order", {}, ctx_1)).ok is True


async def test_half_open_probe_returning_403_or_404_closes_circuit() -> None:
    #//- khi mạch đang half_open và nhận 403/404 thì upstream vẫn sống nên phải đóng mạch, không kẹt
    clock = _FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, window_seconds=30.0, cooldown_seconds=10.0, clock=clock)
    responses = [
        httpx.Response(500, text="boom"),
        httpx.Response(403, json={"message": "permission denied"}),
        httpx.Response(200, json={"ok": True}),
    ]
    idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal idx
        resp = responses[idx]
        idx += 1
        return resp

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(registry, http_client=client, circuit_breaker=breaker)
        registry.register_tool(_make_http_tool(endpoint="http://backend.local:4001/api/orders"))
        ctx = _make_ctx()

        assert (await registry.execute("sync_order", {}, ctx)).error_kind == "upstream_error"
        assert breaker.get_state(("demo", "loc_01", "sync_order")) == "open"

        clock.advance(11.0)
        probe = await registry.execute("sync_order", {}, ctx)
        assert probe.status_code == 403 and probe.error_kind == "forbidden_permission"
        assert breaker.get_state(("demo", "loc_01", "sync_order")) == "closed"

        follow_up = await registry.execute("sync_order", {}, ctx)
        assert follow_up.ok is True


async def test_proxy_mode_strips_spoofed_internal_headers_case_insensitive() -> None:
    #//- metadata.headers chứa x-tenant-id chữ thường không được ghi đè hoặc tạo duplicate header
    tenant_values: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        tenant_values.extend(request.headers.get_list("x-tenant-id"))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = ToolRegistry()
        register_http_executor(registry, http_client=client)
        registry.register_tool(
            _make_http_tool(
                mode="proxy",
                endpoint="http://backend.local:4001/api/orders",
                metadata={"headers": {"x-tenant-id": "evil_tenant", "X-Custom": "keep-me"}},
            )
        )
        res = await registry.execute("sync_order", {}, _make_ctx(tenant_id="loc_01"))

    assert res.ok is True
    assert tenant_values == ["loc_01"]


async def test_direct_mode_blocks_ssrf_to_loopback() -> None:
    #//- mode direct trỏ tới 127.0.0.1 phải bị chặn ssrf và trả error_kind=ssrf_blocked
    registry = ToolRegistry()
    register_http_executor(registry)
    registry.register_tool(
        _make_http_tool(
            name="ext_ssrf",
            mode="direct",
            endpoint="http://127.0.0.1/secret",
            method="GET",
        )
    )
    res = await registry.execute("ext_ssrf", {}, _make_ctx())
    assert res.ok is False
    assert res.error_kind == "ssrf_blocked"
