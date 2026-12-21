#//- kiểm thử fallback 3 tầng của TieredLLMGateway và khôi phục tool call an toàn theo project
import pytest

from app.core.context import ExecutionContext
from app.core.errors import LLMGatewayError
from app.llm.contract import LLMChunk, LLMProviderConfig, LLMResponse
from app.llm.gateway import TieredLLMGateway
from app.llm.recovery import recover_tool_calls


def _sample_tiers() -> list[LLMProviderConfig]:
    return [
        LLMProviderConfig(name="tier1", api_key="k1", model="model-1"),
        LLMProviderConfig(name="tier2", api_key="k2", model="model-2"),
        LLMProviderConfig(name="tier3", api_key="k3", model="model-3"),
    ]


def _sample_ctx() -> ExecutionContext:
    return ExecutionContext(project_code="demo", tenant_id="default")


def _sample_tools() -> list[dict]:
    return [
        {"type": "function", "function": {"name": "search_rag", "parameters": {}}},
        {"type": "function", "function": {"name": "calculate_math", "parameters": {}}},
    ]


async def test_gateway_falls_back_tier1_to_tier2_to_tier3() -> None:
    #//- mock tier 1 timeout và tier 2 lỗi 500 -> tự fallback thành công sang tier 3
    called: list[str] = []

    async def fake_invoker(tier: LLMProviderConfig, _messages, _tools) -> LLMResponse:
        called.append(tier.name)
        if tier.name == "tier1":
            raise TimeoutError("tier1 timed out")
        if tier.name == "tier2":
            raise RuntimeError("tier2 unavailable")
        return LLMResponse(content="ok from tier3", model=tier.model)

    gateway = TieredLLMGateway(_sample_tiers(), invoker=fake_invoker)
    response = await gateway.invoke(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        context=_sample_ctx(),
    )
    assert called == ["tier1", "tier2", "tier3"]
    assert response.tier_name == "tier3"
    assert response.content == "ok from tier3"


async def test_gateway_raises_when_all_tiers_fail() -> None:
    #//- toàn bộ 3 tier đều lỗi phải raise LLMGatewayError
    async def failing_invoker(tier: LLMProviderConfig, _messages, _tools) -> LLMResponse:
        raise RuntimeError(f"{tier.name} failed")

    gateway = TieredLLMGateway(_sample_tiers(), invoker=failing_invoker)
    with pytest.raises(LLMGatewayError):
        await gateway.invoke(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            context=_sample_ctx(),
        )


def test_recover_tool_calls_supports_json_python_xml_and_blocks_other_project() -> None:
    #//- hỗ trợ recover json, python dict và xml; chặn tool thuộc project khác và payload độc hại
    allowed = {"search_rag", "calculate_math"}

    xml_text = '<tool_call>{"name": "search_rag", "arguments": {"query": "bảng giá"}}</tool_call>'
    calls = recover_tool_calls(xml_text, allowed)
    assert len(calls) == 1
    assert calls[0].name == "search_rag"
    assert calls[0].arguments == {"query": "bảng giá"}
    assert calls[0].recovered is True

    py_block = "```python\n{'name': 'calculate_math', 'arguments': {'expr': '2+2'}}\n```"
    py_calls = recover_tool_calls(py_block, allowed)
    assert len(py_calls) == 1
    assert py_calls[0].name == "calculate_math"

    #//- chặn tool không nằm trong allowed_tools của project hiện tại
    forbidden = '<tool_call>{"name": "other_project_delete_db", "arguments": {}}</tool_call>'
    assert recover_tool_calls(forbidden, allowed) == []

    #//- chặn payload python chứa lệnh nguy hiểm vì dùng ast.literal_eval
    malicious = "```python\n__import__('os').system('echo hacked')\n```"
    assert recover_tool_calls(malicious, allowed) == []

    #//- recover được json object hợp lệ nằm xen trong văn bản thường
    inline_text = (
        'Để tôi tra cứu giúp bạn: {"name": "search_rag", "arguments": {"query": "địa chỉ"}} xong nhé.'
    )
    inline_calls = recover_tool_calls(inline_text, allowed)
    assert len(inline_calls) == 1
    assert inline_calls[0].name == "search_rag"
    assert inline_calls[0].arguments == {"query": "địa chỉ"}
    assert inline_calls[0].recovered is True


async def test_gateway_auto_recovers_xml_tool_call() -> None:
    #//- khi model trả text xml thay vì structured tool_calls thì gateway tự recover đúng tool được phép
    async def fake_invoker(tier: LLMProviderConfig, _messages, _tools) -> LLMResponse:
        return LLMResponse(
            content='<tool_call>{"name": "search_rag", "arguments": {"query": "giờ mở cửa"}}</tool_call>',
            model=tier.model,
        )

    gateway = TieredLLMGateway(_sample_tiers()[:1], invoker=fake_invoker)
    response = await gateway.invoke(
        messages=[{"role": "user", "content": "mấy giờ mở cửa"}],
        tools=_sample_tools(),
        context=_sample_ctx(),
    )
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].name == "search_rag"
    assert response.tool_calls[0].recovered is True


async def test_gateway_stream_falls_back_before_emitting_and_raises_after_emitting() -> None:
    #//- tier 1 lỗi trước khi phát chunk thì fallback sang tier 2 thành công
    called: list[str] = []

    async def fake_stream_ok(tier: LLMProviderConfig, _messages, _tools):
        called.append(tier.name)
        if tier.name == "tier1":
            raise TimeoutError("tier1 failed before first token")
        yield LLMChunk(delta="Xin ", model=tier.model)
        yield LLMChunk(delta="chào", model=tier.model)
        yield LLMChunk(done=True, model=tier.model)

    gateway = TieredLLMGateway(_sample_tiers()[:2], stream_invoker=fake_stream_ok)
    chunks = [
        chunk
        async for chunk in gateway.stream(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            context=_sample_ctx(),
        )
    ]
    assert called == ["tier1", "tier2"]
    assert "".join(c.delta for c in chunks) == "Xin chào"
    assert chunks[0].tier_name == "tier2"

    #//- đã phát chunk nội dung rồi mới lỗi thì phải báo lỗi ngay, cấm fallback ghép lẫn 2 câu
    called_mid: list[str] = []

    async def fake_stream_mid_error(tier: LLMProviderConfig, _messages, _tools):
        called_mid.append(tier.name)
        yield LLMChunk(delta="Một phần", model=tier.model)
        raise RuntimeError("connection dropped mid-stream")

    gateway_mid = TieredLLMGateway(_sample_tiers()[:2], stream_invoker=fake_stream_mid_error)
    with pytest.raises(LLMGatewayError, match="stream interrupted"):
        async for _ in gateway_mid.stream(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            context=_sample_ctx(),
        ):
            pass
    assert called_mid == ["tier1"]


async def test_gateway_stream_raises_when_all_tiers_fail() -> None:
    #//- toàn bộ tier đều lỗi trước khi phát chunk phải raise LLMGatewayError
    async def failing_stream(tier: LLMProviderConfig, _messages, _tools):
        raise RuntimeError(f"{tier.name} stream down")
        yield  # pragma: no cover

    gateway = TieredLLMGateway(_sample_tiers(), stream_invoker=failing_stream)
    with pytest.raises(LLMGatewayError):
        async for _ in gateway.stream(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            context=_sample_ctx(),
        ):
            pass
