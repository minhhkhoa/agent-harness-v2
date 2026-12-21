#//- triển khai TieredLLMGateway hỗ trợ fallback 3 tầng và tự động recover tool call
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from openai import AsyncOpenAI

from app.core.config import Settings
from app.core.context import ExecutionContext
from app.core.errors import LLMGatewayError
from app.llm.contract import LLMChunk, LLMProviderConfig, LLMResponse, ToolCallRecord
from app.llm.recovery import recover_tool_calls

TierInvoker = Callable[
    [LLMProviderConfig, list[dict[str, Any]], list[dict[str, Any]] | None],
    Any,
]


def load_llm_tiers_from_settings(settings: Settings) -> list[LLMProviderConfig]:
    #//- đọc tối đa 3 tier llm từ env, bỏ qua tier chưa cấu hình api_key hoặc model
    tiers: list[LLMProviderConfig] = []
    raw_tiers = [
        ("tier1", settings.llm_tier1_base_url, settings.llm_tier1_api_key, settings.llm_tier1_model),
        ("tier2", settings.llm_tier2_base_url, settings.llm_tier2_api_key, settings.llm_tier2_model),
        ("tier3", settings.llm_tier3_base_url, settings.llm_tier3_api_key, settings.llm_tier3_model),
    ]
    for name, base_url, api_key, model in raw_tiers:
        if api_key and api_key.strip() and model and model.strip():
            tiers.append(
                LLMProviderConfig(
                    name=name,
                    base_url=base_url.strip() if base_url and base_url.strip() else None,
                    api_key=api_key.strip(),
                    model=model.strip(),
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


class TieredLLMGateway:
    #//- cổng gọi llm có fallback tuần tự giữa các tier và tự khôi phục tool call từ text
    def __init__(
        self,
        tiers: list[LLMProviderConfig],
        invoker: TierInvoker | None = None,
    ) -> None:
        self._tiers = list(tiers)
        self._invoker = invoker or self._default_openai_invoke

    async def _default_openai_invoke(
        self,
        tier: LLMProviderConfig,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> LLMResponse:
        #//- gọi endpoint tương thích openai bằng AsyncOpenAI theo cấu hình của từng tier
        client = AsyncOpenAI(
            api_key=tier.api_key,
            base_url=tier.base_url,
            timeout=tier.timeout_seconds,
        )
        try:
            kwargs: dict[str, Any] = {
                "model": tier.model,
                "messages": messages,
            }
            if tools:
                kwargs["tools"] = tools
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
            )
        finally:
            await client.close()

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        #//- thử lần lượt từng tier, nếu tất cả lỗi thì ném LLMGatewayError rõ ràng
        if not self._tiers:
            raise LLMGatewayError("no llm tiers configured")

        errors: list[str] = []
        allowed_tools = _extract_tool_names(tools)

        for tier in self._tiers:
            try:
                response = await self._invoker(tier, messages, tools)
                if not response.tool_calls and response.content and allowed_tools:
                    recovered = recover_tool_calls(response.content, allowed_tools)
                    if recovered:
                        response = response.model_copy(update={"tool_calls": recovered})
                return response.model_copy(update={"tier_name": tier.name})
            except Exception as exc:
                errors.append(f"{tier.name}({tier.model}): {type(exc).__name__}: {exc}")

        raise LLMGatewayError(
            f"all llm tiers failed for project '{context.project_code}' feature '{feature}': "
            + " | ".join(errors)
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        #//- stream tối giản cho slice 1 bằng cách phát lại kết quả invoke, sẽ nâng cấp token stream ở slice 2
        response = await self.invoke(messages, tools, context, feature=feature)
        if response.content:
            yield LLMChunk(
                delta=response.content,
                tier_name=response.tier_name,
                model=response.model,
                done=False,
            )
        yield LLMChunk(delta="", tier_name=response.tier_name, model=response.model, done=True)
