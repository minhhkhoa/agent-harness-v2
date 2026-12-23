#//- triển khai TieredLLMGateway hỗ trợ fallback 3 tầng, retry lỗi tạm thời, cache client và recover tool call
import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    InternalServerError,
    RateLimitError,
)

from app.core.config import Settings
from app.core.context import ExecutionContext
from app.core.errors import LLMGatewayError
from app.llm.contract import LLMChunk, LLMProviderConfig, LLMResponse, ToolCallRecord
from app.llm.recovery import recover_tool_calls

TierInvoker = Callable[
    [LLMProviderConfig, list[dict[str, Any]], list[dict[str, Any]] | None],
    Any,
]
StreamTierInvoker = Callable[
    [LLMProviderConfig, list[dict[str, Any]], list[dict[str, Any]] | None],
    AsyncIterator[LLMChunk],
]


def load_llm_tiers_from_settings(settings: Settings) -> list[LLMProviderConfig]:
    #//- đọc tối đa 3 tier llm từ env, bỏ qua tier chưa cấu hình api_key hoặc model
    tiers: list[LLMProviderConfig] = []
    raw_tiers = [
        (
            "tier1",
            settings.llm_tier1_base_url,
            settings.llm_tier1_api_key,
            settings.llm_tier1_model,
            settings.llm_tier1_disable_thinking,
        ),
        (
            "tier2",
            settings.llm_tier2_base_url,
            settings.llm_tier2_api_key,
            settings.llm_tier2_model,
            settings.llm_tier2_disable_thinking,
        ),
        (
            "tier3",
            settings.llm_tier3_base_url,
            settings.llm_tier3_api_key,
            settings.llm_tier3_model,
            settings.llm_tier3_disable_thinking,
        ),
    ]
    for name, base_url, api_key, model, disable_thinking in raw_tiers:
        if api_key and api_key.strip() and model and model.strip():
            tiers.append(
                LLMProviderConfig(
                    name=name,
                    base_url=base_url.strip() if base_url and base_url.strip() else None,
                    api_key=api_key.strip(),
                    model=model.strip(),
                    disable_thinking=disable_thinking,
                )
            )
    return tiers


def _extract_tool_names(tools: list[dict[str, Any]] | None) -> set[str]:
    #//- trích xuất tập tên tool được phép dùng cho project hiện tại từ tool schema openai
    if not tools:
        return set()
    names: set[str] = set()
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            names.add(fn["name"].strip())
        elif isinstance(tool.get("name"), str):
            names.add(tool["name"].strip())
    return {name for name in names if name}


_RETRYABLE_EXCEPTIONS: tuple[type[BaseException], ...] = (
    RateLimitError,
    APITimeoutError,
    APIConnectionError,
    InternalServerError,
    TimeoutError,
)


def _is_retryable_error(exc: BaseException) -> bool:
    #//- xác định lỗi mạng/timeout/rate-limit/5xx tạm thời có thể retry ngắn ngay trên tier hiện tại
    return isinstance(exc, _RETRYABLE_EXCEPTIONS)


def _extract_cached_tokens(usage: Any) -> int:
    #//- trích xuất cached tokens theo chuẩn openai (prompt_tokens_details) hoặc deepseek (prompt_cache_hit_tokens)
    if usage is None:
        return 0
    details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        cached = getattr(details, "cached_tokens", None)
        if cached is not None:
            return max(0, int(cached))
    hit_tokens = getattr(usage, "prompt_cache_hit_tokens", None)
    if hit_tokens is not None:
        return max(0, int(hit_tokens))
    return 0


def _tier_cache_key(tier: LLMProviderConfig) -> tuple[str, str | None, str, float]:
    #//- tạo khóa cache ổn định cho AsyncOpenAI client theo đúng thông số kết nối của tier
    return (tier.name, tier.base_url, tier.api_key, tier.timeout_seconds)


class TieredLLMGateway:
    #//- cổng gọi llm có fallback tuần tự giữa các tier, retry ngắn lỗi tạm thời và cache connection pool
    def __init__(
        self,
        tiers: list[LLMProviderConfig],
        invoker: TierInvoker | None = None,
        stream_invoker: StreamTierInvoker | None = None,
        max_retries: int = 1,
        retry_backoff_seconds: float = 0.2,
    ) -> None:
        self._tiers = list(tiers)
        self._invoker = invoker or self._default_openai_invoke
        self._stream_invoker = stream_invoker or self._default_openai_stream
        self._max_retries = max(0, max_retries)
        self._retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._clients: dict[tuple[str, str | None, str, float], AsyncOpenAI] = {}

    def _get_or_create_client(self, tier: LLMProviderConfig) -> AsyncOpenAI:
        #//- tái sử dụng AsyncOpenAI client theo tier để tận dụng http connection pool
        key = _tier_cache_key(tier)
        client = self._clients.get(key)
        if client is None:
            client = AsyncOpenAI(
                api_key=tier.api_key,
                base_url=tier.base_url,
                timeout=tier.timeout_seconds,
            )
            self._clients[key] = client
        return client

    async def aclose(self) -> None:
        #//- đóng sạch toàn bộ AsyncOpenAI client đã cache khi server shutdown
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            await client.close()

    async def _default_openai_invoke(
        self,
        tier: LLMProviderConfig,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        #//- gọi endpoint tương thích openai bằng client đã cache theo từng tier
        client = self._get_or_create_client(tier)
        kwargs: dict[str, Any] = {
            "model": tier.model,
            "messages": messages,
        }
        if tools:
            kwargs["tools"] = tools
        if tier.disable_thinking:
            #//- tắt chế độ suy luận (thinking) qua extra_body theo chuẩn openai-compatible
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        completion = await client.chat.completions.create(**kwargs)
        choice = completion.choices[0].message
        tool_calls: list[ToolCallRecord] = []
        for tc in choice.tool_calls or []:
            raw_args = tc.function.arguments or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else {}
            except json.JSONDecodeError:
                parsed_args = {}
            tool_calls.append(
                ToolCallRecord(
                    id=tc.id or "",
                    name=tc.function.name,
                    arguments=parsed_args if isinstance(parsed_args, dict) else {},
                    recovered=False,
                )
            )
        usage = completion.usage
        return LLMResponse(
            content=choice.content or "",
            tool_calls=tool_calls,
            model=completion.model or tier.model,
            tier_name=tier.name,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            total_tokens=usage.total_tokens if usage else 0,
            cached_tokens=_extract_cached_tokens(usage),
        )

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        #//- retry ngắn lỗi tạm thời ngay trên tier hiện tại rồi mới fallback sang tier kế tiếp
        if not self._tiers:
            raise LLMGatewayError("no llm tiers configured")

        errors: list[str] = []
        allowed_tools = _extract_tool_names(tools)

        for tier in self._tiers:
            for attempt in range(self._max_retries + 1):
                try:
                    response = await self._invoker(tier, messages, tools)
                    if not response.tool_calls and response.content and allowed_tools:
                        recovered = recover_tool_calls(response.content, allowed_tools)
                        if recovered:
                            response = response.model_copy(update={"tool_calls": recovered})
                    return response.model_copy(update={"tier_name": tier.name})
                except Exception as exc:
                    errors.append(f"{tier.name}({tier.model})[try={attempt + 1}]: {type(exc).__name__}: {exc}")
                    if _is_retryable_error(exc) and attempt < self._max_retries:
                        if self._retry_backoff_seconds > 0:
                            await asyncio.sleep(self._retry_backoff_seconds * (attempt + 1))
                        continue
                    break

        raise LLMGatewayError(
            f"all llm tiers failed for project '{context.project_code}' feature '{feature}': "
            + " | ".join(errors)
        )

    async def _default_openai_stream(
        self,
        tier: LLMProviderConfig,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> AsyncIterator[LLMChunk]:
        #//- gọi endpoint tương thích openai với stream=true bằng client đã cache theo tier
        client = self._get_or_create_client(tier)
        kwargs: dict[str, Any] = {
            "model": tier.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = tools
        if tier.disable_thinking:
            #//- tắt chế độ suy luận (thinking) qua extra_body theo chuẩn openai-compatible khi stream
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        stream = await client.chat.completions.create(**kwargs)
        last_model = tier.model
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        cached_tokens = 0
        async for event in stream:
            if getattr(event, "model", None):
                last_model = event.model
            usage = getattr(event, "usage", None)
            if usage is not None:
                prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
                completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
                total_tokens = int(getattr(usage, "total_tokens", 0) or 0)
                cached_tokens = _extract_cached_tokens(usage)
            choices = getattr(event, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            content = getattr(delta, "content", None) if delta is not None else None
            if content:
                yield LLMChunk(
                    delta=content,
                    tier_name=tier.name,
                    model=last_model,
                    done=False,
                )
        yield LLMChunk(
            delta="",
            tier_name=tier.name,
            model=last_model,
            done=True,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cached_tokens=cached_tokens,
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        #//- chỉ retry/fallback khi lỗi trước lúc phát chunk nội dung; đã phát rồi thì báo lỗi ngay
        if not self._tiers:
            raise LLMGatewayError("no llm tiers configured")

        errors: list[str] = []
        for tier in self._tiers:
            for attempt in range(self._max_retries + 1):
                emitted_any = False
                try:
                    async for chunk in self._stream_invoker(tier, messages, tools):
                        if chunk.delta:
                            emitted_any = True
                        yield chunk.model_copy(update={"tier_name": tier.name})
                    return
                except Exception as exc:
                    if emitted_any:
                        raise LLMGatewayError(
                            f"stream interrupted after emitting content on {tier.name}({tier.model}) "
                            f"for project '{context.project_code}' feature '{feature}': "
                            f"{type(exc).__name__}: {exc}"
                        ) from exc
                    errors.append(f"{tier.name}({tier.model})[try={attempt + 1}]: {type(exc).__name__}: {exc}")
                    if _is_retryable_error(exc) and attempt < self._max_retries:
                        if self._retry_backoff_seconds > 0:
                            await asyncio.sleep(self._retry_backoff_seconds * (attempt + 1))
                        continue
                    break

        raise LLMGatewayError(
            f"all llm tiers failed while streaming for project '{context.project_code}' "
            f"feature '{feature}': " + " | ".join(errors)
        )
