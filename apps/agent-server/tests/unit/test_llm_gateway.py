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

    gateway = TieredLLMGateway(_sample_tiers(), invoker=fake_invoker, retry_backoff_seconds=0.0)
    response = await gateway.invoke(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        context=_sample_ctx(),
    )
    #//- tier1 ném TimeoutError (tạm thời) nên retry 1 lần trước khi sang tier2; tier2 RuntimeError sang thẳng tier3
    assert called == ["tier1", "tier1", "tier2", "tier3"]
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

    gateway = TieredLLMGateway(_sample_tiers()[:2], stream_invoker=fake_stream_ok, retry_backoff_seconds=0.0)
    chunks = [
        chunk
        async for chunk in gateway.stream(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            context=_sample_ctx(),
        )
    ]
    #//- tier1 TimeoutError nên retry 1 lần trước khi fallback sang tier2
    assert called == ["tier1", "tier1", "tier2"]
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


async def test_gateway_retries_transient_error_before_fallback() -> None:
    #//- lỗi tạm thời lần 1 trên tier 1 phải retry ngay trên tier 1 và thành công mà không fallback sớm
    calls: list[str] = []

    async def flaky_invoker(tier: LLMProviderConfig, _messages, _tools) -> LLMResponse:
        calls.append(tier.name)
        if tier.name == "tier1" and len(calls) == 1:
            raise TimeoutError("transient timeout")
        return LLMResponse(content="recovered on tier1", model=tier.model)

    gateway = TieredLLMGateway(
        _sample_tiers()[:2],
        invoker=flaky_invoker,
        max_retries=1,
        retry_backoff_seconds=0.0,
    )
    response = await gateway.invoke(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        context=_sample_ctx(),
    )
    assert calls == ["tier1", "tier1"]
    assert response.tier_name == "tier1"
    assert response.content == "recovered on tier1"


async def test_gateway_retries_exhausted_or_permanent_error_falls_back_tier2() -> None:
    #//- lỗi vĩnh viễn không retry trên tier 1 mà fallback thẳng sang tier 2
    perm_calls: list[str] = []

    async def perm_invoker(tier: LLMProviderConfig, _messages, _tools) -> LLMResponse:
        perm_calls.append(tier.name)
        if tier.name == "tier1":
            raise ValueError("invalid request payload")
        return LLMResponse(content="ok tier2", model=tier.model)

    gateway_perm = TieredLLMGateway(
        _sample_tiers()[:2],
        invoker=perm_invoker,
        max_retries=2,
        retry_backoff_seconds=0.0,
    )
    res_perm = await gateway_perm.invoke([{"role": "user", "content": "hi"}], None, _sample_ctx())
    assert perm_calls == ["tier1", "tier2"]
    assert res_perm.tier_name == "tier2"

    #//- lỗi tạm thời hết số lượt retry trên tier 1 mới fallback sang tier 2
    retry_calls: list[str] = []

    async def timeout_invoker(tier: LLMProviderConfig, _messages, _tools) -> LLMResponse:
        retry_calls.append(tier.name)
        if tier.name == "tier1":
            raise TimeoutError("still timing out")
        return LLMResponse(content="ok tier2 after retries", model=tier.model)

    gateway_retry = TieredLLMGateway(
        _sample_tiers()[:2],
        invoker=timeout_invoker,
        max_retries=1,
        retry_backoff_seconds=0.0,
    )
    res_retry = await gateway_retry.invoke([{"role": "user", "content": "hi"}], None, _sample_ctx())
    assert retry_calls == ["tier1", "tier1", "tier2"]
    assert res_retry.tier_name == "tier2"


async def test_gateway_caches_clients_and_aclose_shuts_them_down() -> None:
    #//- kiểm tra cache AsyncOpenAI client theo tier và aclose() đóng sạch toàn bộ client đã cache
    gateway = TieredLLMGateway(_sample_tiers()[:2])
    tier1, tier2 = _sample_tiers()[:2]

    c1_a = gateway._get_or_create_client(tier1)
    c1_b = gateway._get_or_create_client(tier1)
    c2 = gateway._get_or_create_client(tier2)

    assert c1_a is c1_b
    assert c1_a is not c2
    assert len(gateway._clients) == 2

    closed: list[str] = []

    async def fake_close_1() -> None:
        closed.append("tier1")

    async def fake_close_2() -> None:
        closed.append("tier2")

    c1_a.close = fake_close_1  # type: ignore[method-assign]
    c2.close = fake_close_2  # type: ignore[method-assign]

    await gateway.aclose()
    assert len(gateway._clients) == 0
    assert closed == ["tier1", "tier2"]


def test_load_llm_tiers_reads_disable_thinking_flags() -> None:
    #//- kiểm tra load_llm_tiers_from_settings đọc đúng cờ disable_thinking cho từng tier
    from app.core.config import Settings
    from app.llm.gateway import load_llm_tiers_from_settings

    settings = Settings(
        _env_file=None,
        llm_tier1_api_key="k1",
        llm_tier1_model="m1",
        llm_tier1_disable_thinking=True,
        llm_tier2_api_key="k2",
        llm_tier2_model="m2",
    )
    tiers = load_llm_tiers_from_settings(settings)
    assert len(tiers) == 2
    assert tiers[0].disable_thinking is True
    assert tiers[1].disable_thinking is False


async def test_gateway_sends_extra_body_when_disable_thinking_enabled() -> None:
    #//- kiểm tra invoke và stream chỉ gửi extra_body thinking disabled khi cờ được bật
    from types import SimpleNamespace

    captured_kwargs: list[dict] = []

    async def fake_create(**kwargs):
        captured_kwargs.append(kwargs)
        if kwargs.get("stream"):
            async def _gen():
                yield SimpleNamespace(
                    model=kwargs["model"],
                    usage=None,
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="ok"))],
                )
            return _gen()
        return SimpleNamespace(
            model=kwargs["model"],
            usage=None,
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[]))],
        )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)),
        close=lambda: None,
    )

    tier_off = LLMProviderConfig(name="tier1", api_key="k1", model="m1", disable_thinking=True)
    tier_on = LLMProviderConfig(name="tier2", api_key="k2", model="m2", disable_thinking=False)
    gateway = TieredLLMGateway([tier_off, tier_on])
    gateway._get_or_create_client = lambda _tier: fake_client  # type: ignore[method-assign]

    await gateway._default_openai_invoke(tier_off, [{"role": "user", "content": "hi"}], None)
    await gateway._default_openai_invoke(tier_on, [{"role": "user", "content": "hi"}], None)
    _ = [c async for c in gateway._default_openai_stream(tier_off, [{"role": "user", "content": "hi"}], None)]
    _ = [c async for c in gateway._default_openai_stream(tier_on, [{"role": "user", "content": "hi"}], None)]

    assert captured_kwargs[0].get("extra_body") == {"thinking": {"type": "disabled"}}
    assert "extra_body" not in captured_kwargs[1]
    assert captured_kwargs[2].get("extra_body") == {"thinking": {"type": "disabled"}}
    assert "extra_body" not in captured_kwargs[3]
