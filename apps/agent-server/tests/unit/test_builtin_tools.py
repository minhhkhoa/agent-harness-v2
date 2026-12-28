#//- unit test nghiệm thu cho slice 4a (built-in tools, ssrf guard, image pipeline)
import base64
import io
import ipaddress
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from PIL import Image

from app.core.context import ExecutionContext
from app.tools import ToolRegistry
from app.tools.builtin import (
    SSRFBlockedError,
    calculate_math,
    calculate_relative_date,
    fetch_web_page,
    format_safe_image_history_text,
    get_current_time,
    register_builtin_tools,
    resolve_image_to_data_uri,
    search_web,
    validate_public_url,
)


def _make_ctx(timezone: str | None = "Asia/Ho_Chi_Minh") -> ExecutionContext:
    #//- tạo execution context mẫu cho test
    return ExecutionContext(
        project_code="demo",
        tenant_id="loc_01",
        session_id="sess_4a",
        timezone=timezone,
    )


def _make_test_image_data_uri(width: int = 2000, height: int = 1000, fmt: str = "PNG") -> str:
    #//- tạo ảnh thật trong bộ nhớ để test validate mime và resize/nén
    img = Image.new("RGB", (width, height), color=(120, 180, 220))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/{fmt.lower()};base64,{encoded}"


def test_calculate_math_valid_and_blocks_unsafe_expressions() -> None:
    #//- kiểm tra biểu thức hợp lệ và chặn tuyệt đối mã nguy hiểm
    assert calculate_math("(2 + 3) * 4 - sqrt(16)")["result"] == 16.0
    assert calculate_math("round(pi, 2)")["result"] == 3.14

    unsafe_cases = [
        "__import__('os').system('echo hacked')",
        "open('/etc/passwd')",
        "(1).__class__.__mro__",
        "10 ** 5000",
        "9 ** 1000",
        "exp(1000)",
        "eval('1+1')",
    ]
    for expr in unsafe_cases:
        with pytest.raises(ValueError):
            calculate_math(expr)


def test_datetime_tools_respect_execution_context_timezone() -> None:
    #//- kiểm tra lấy giờ và tính ngày tương đối theo múi giờ từ ExecutionContext
    ctx_ny = _make_ctx(timezone="America/New_York")
    now_res = get_current_time(ctx_ny)
    assert now_res["timezone"] == "America/New_York"

    rel_res = calculate_relative_date(
        ctx_ny,
        days_offset=3,
        weeks_offset=1,
        base_date="2026-01-10T09:00:00",
    )
    assert rel_res["target_date"] == "2026-01-20"
    assert rel_res["timezone"] == "America/New_York"


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1/admin",
        "http://10.0.0.5/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/admin",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "https://demo.ngrok-free.app/image.png",
        "https://sub.trycloudflare.com/test",
        "file:///etc/passwd",
        "http://user:pass@example.com/a",
    ],
)
async def test_ssrf_guard_blocks_private_tunnel_and_invalid_scheme(blocked_url: str) -> None:
    #//- đảm bảo ssrf_guard chặn ip nội bộ, metadata, domain tunnel và scheme lạ
    with pytest.raises(SSRFBlockedError):
        await validate_public_url(blocked_url)


async def test_ssrf_guard_blocks_redirect_to_private_ip() -> None:
    #//- chặn kịch bản domain public redirect sang localhost
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        with patch(
            "app.tools.builtin.ssrf_guard._resolve_host_ips",
            return_value=[ipaddress.ip_address("93.184.216.34")],
        ):
            with pytest.raises(SSRFBlockedError):
                await fetch_web_page("https://example.com/redirect", http_client=client)


async def test_image_pipeline_validates_resizes_and_masks_history() -> None:
    #//- xác thực ảnh thật được resize xuống <= max_dim và placeholder không chứa base64
    data_uri = _make_test_image_data_uri(width=2000, height=1000, fmt="PNG")
    result = await resolve_image_to_data_uri(data_uri, max_dim=800, quality=80)
    assert result["width"] == 800
    assert result["height"] == 400
    assert result["data_uri"].startswith("data:image/")
    assert "base64" not in result["history_placeholder"]

    placeholder = format_safe_image_history_text(
        mime_type="image/jpeg",
        width=800,
        height=400,
        note="hoa don",
    )
    assert placeholder == "[image: image/jpeg, 800x400, note=hoa don]"

    fake_bytes = base64.b64encode(b"not-an-image").decode("ascii")
    with pytest.raises(ValueError):
        await resolve_image_to_data_uri(f"data:image/png;base64,{fake_bytes}")


async def test_search_web_prefers_tavily_and_falls_back_to_duckduckgo() -> None:
    #//- tavily thành công khi có api key
    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"results": [{"title": "Tavily Hit", "url": "https://example.com", "content": "ok"}]},
        )

    fake_settings = SimpleNamespace(tavily_api_key="tvly-test-key")
    with patch("app.tools.builtin.web_tool.get_settings", return_value=fake_settings):
        async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
            res = await search_web("fastapi", max_results=3, http_client=client)
    assert res["provider"] == "tavily"
    assert res["results"][0]["title"] == "Tavily Hit"

    #//- tavily lỗi -> tự động fallback sang duckduckgo
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    ddg_mock = [{"title": "DDG Hit", "url": "https://ddg.example", "snippet": "fallback"}]
    with (
        patch("app.tools.builtin.web_tool.get_settings", return_value=fake_settings),
        patch("app.tools.builtin.web_tool._search_duckduckgo_sync", return_value=ddg_mock),
    ):
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as client:
            res_fb = await search_web("fastapi", max_results=3, http_client=client)
    assert res_fb["provider"] == "duckduckgo"
    assert res_fb["fallback_from"] == "tavily"
    assert res_fb["results"][0]["title"] == "DDG Hit"


async def test_fetch_web_page_strips_html_and_truncates() -> None:
    #//- lọc thẻ script/style và cắt nội dung theo max_chars
    html_body = (
        "<html><head><title>Demo</title><style>.x{color:red}</style></head>"
        "<body><script>alert(1)</script><h1>Xin chao</h1><p>" + ("noi dung " * 60) + "</p></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html_body, headers={"content-type": "text/html; charset=utf-8"})

    with patch(
        "app.tools.builtin.ssrf_guard._resolve_host_ips",
        return_value=[ipaddress.ip_address("93.184.216.34")],
    ):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            page = await fetch_web_page("https://example.com", http_client=client, max_chars=200)
    assert page["title"] == "Demo"
    assert "alert(1)" not in page["content"]
    assert "color:red" not in page["content"]
    assert page["truncated"] is True
    assert len(page["content"]) <= 200


async def test_tool_registry_executes_builtin_tools_end_to_end() -> None:
    #//- kiểm tra đăng ký và gọi qua ToolRegistry cho cả case thành công lẫn lỗi bảo mật
    registry = ToolRegistry()
    register_builtin_tools(registry)
    ctx = _make_ctx()

    names = {tool.name for tool in registry.list_tools(ctx)}
    assert names == {
        "calculate_math",
        "get_current_time",
        "calculate_relative_date",
        "search_web",
        "fetch_web_page",
        "analyze_image",
        "search_rag",
    }

    ok_res = await registry.execute("calculate_math", {"expression": "10 * 5 + 2"}, ctx)
    assert ok_res.ok is True
    assert ok_res.output["result"] == 52

    bad_math = await registry.execute("calculate_math", {"expression": "__import__('os')"}, ctx)
    assert bad_math.ok is False
    assert bad_math.error_kind == "validation_error"

    overflow_math = await registry.execute("calculate_math", {"expression": "9 ** 1000"}, ctx)
    assert overflow_math.ok is False
    assert overflow_math.error_kind == "validation_error"

    exp_overflow_math = await registry.execute("calculate_math", {"expression": "exp(1000)"}, ctx)
    assert exp_overflow_math.ok is False
    assert exp_overflow_math.error_kind == "validation_error"

    ssrf_res = await registry.execute("fetch_web_page", {"url": "http://127.0.0.1/secret"}, ctx)
    assert ssrf_res.ok is False
    assert ssrf_res.error_kind == "ssrf_blocked"


async def test_image_pipeline_handles_decompression_bomb_and_alpha_webp() -> None:
    #//- bắt DecompressionBombError chuyển thành ValueError
    data_uri = _make_test_image_data_uri(width=100, height=100, fmt="PNG")
    with patch("app.tools.builtin.image_tool.Image.open", side_effect=Image.DecompressionBombError("bomb")):
        with pytest.raises(ValueError, match="điểm ảnh"):
            await resolve_image_to_data_uri(data_uri)

    #//- giữ kênh alpha khi ảnh đầu vào là webp có alpha
    img = Image.new("RGBA", (64, 64), color=(255, 0, 0, 128))
    buf = io.BytesIO()
    img.save(buf, format="WEBP")
    webp_uri = f"data:image/webp;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"
    res = await resolve_image_to_data_uri(webp_uri, max_dim=512, quality=80)
    assert res["mime_type"] == "image/webp"


async def test_image_pipeline_respects_vision_force_base64_false() -> None:
    #//- khi vision_force_base64=False thì vẫn kiểm tra ssrf nhưng không tải ảnh hay encode base64
    fake_settings = SimpleNamespace(
        vision_force_base64=False,
        vision_image_max_dim=1536,
        vision_image_quality=85,
    )
    with (
        patch("app.tools.builtin.image_tool.get_settings", return_value=fake_settings),
        patch(
            "app.tools.builtin.ssrf_guard._resolve_host_ips",
            return_value=[ipaddress.ip_address("93.184.216.34")],
        ),
        patch("app.tools.builtin.image_tool.safe_http_get_bytes") as mock_get,
    ):
        res = await resolve_image_to_data_uri("https://example.com/photo.png")
    assert res["source_type"] == "url"
    assert res["data_uri"] == "https://example.com/photo.png"
    assert res["source_url"] == "https://example.com/photo.png"
    assert mock_get.call_count == 0
    assert "base64" not in res["history_placeholder"]
