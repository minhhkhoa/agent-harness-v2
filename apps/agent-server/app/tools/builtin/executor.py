#//- executor thực thi các built-in tool và hàm đăng ký vào tool registry
import time
from typing import Any

import httpx

from app.core.context import ExecutionContext
from app.core.enums import BuiltinToolName, ToolAccessLevel, ToolExecutionMode, ToolSource
from app.core.http_client import BaseToolHttpClient
from app.knowledge.contract import KnowledgeClient
from app.routing.intent_router import IntentRouter
from app.tools.builtin.datetime_tool import calculate_relative_date, get_current_time
from app.tools.builtin.image_tool import analyze_image
from app.tools.builtin.math_tool import calculate_math
from app.tools.builtin.rag_tool import search_rag
from app.tools.builtin.ssrf_guard import SSRFBlockedError
from app.tools.builtin.web_tool import fetch_web_page, search_web
from app.tools.contract import ToolContract, ToolResult
from app.tools.registry import ToolRegistry


def get_builtin_tool_contracts() -> list[ToolContract]:
    #//- khai báo danh sách 6 tool built-in chuẩn với access_level=read và source=builtin
    return [
        ToolContract(
            name=BuiltinToolName.CALCULATE_MATH,
            description="Tính toán biểu thức toán học an toàn bằng AST parser (không dùng eval).",
            input_schema={
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "description": "Biểu thức toán học cần tính"},
                },
                "required": ["expression"],
            },
            access_level=ToolAccessLevel.READ,
            source=ToolSource.BUILTIN,
            execution_mode=ToolExecutionMode.LOCAL,
        ),
        ToolContract(
            name=BuiltinToolName.GET_CURRENT_TIME,
            description="Lấy ngày giờ hiện tại theo múi giờ động của người dùng hoặc hệ thống.",
            input_schema={
                "type": "object",
                "properties": {
                    "timezone": {"type": "string", "description": "Tên múi giờ IANA tùy chọn"},
                },
            },
            access_level=ToolAccessLevel.READ,
            source=ToolSource.BUILTIN,
            execution_mode=ToolExecutionMode.LOCAL,
        ),
        ToolContract(
            name=BuiltinToolName.CALCULATE_RELATIVE_DATE,
            description="Tính ngày giờ tương đối (cộng/trừ ngày, tuần, giờ) theo múi giờ động.",
            input_schema={
                "type": "object",
                "properties": {
                    "days_offset": {"type": "integer", "default": 0},
                    "weeks_offset": {"type": "integer", "default": 0},
                    "hours_offset": {"type": "integer", "default": 0},
                    "base_date": {"type": "string", "description": "Mốc ngày ISO tùy chọn"},
                    "timezone": {"type": "string", "description": "Tên múi giờ IANA tùy chọn"},
                },
            },
            access_level=ToolAccessLevel.READ,
            source=ToolSource.BUILTIN,
            execution_mode=ToolExecutionMode.LOCAL,
        ),
        ToolContract(
            name=BuiltinToolName.SEARCH_WEB,
            description="Tìm kiếm thông tin thời gian thực trên web (ưu tiên Tavily, fallback DuckDuckGo).",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Từ khóa cần tìm kiếm"},
                    "max_results": {"type": "integer", "default": 5, "minimum": 1, "maximum": 10},
                },
                "required": ["query"],
            },
            access_level=ToolAccessLevel.READ,
            source=ToolSource.BUILTIN,
            execution_mode=ToolExecutionMode.LOCAL,
        ),
        ToolContract(
            name=BuiltinToolName.FETCH_WEB_PAGE,
            description="Tải và trích xuất văn bản sạch từ URL công khai (có chống SSRF).",
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL công khai cần đọc"},
                    "max_chars": {"type": "integer", "default": 12000},
                },
                "required": ["url"],
            },
            access_level=ToolAccessLevel.READ,
            source=ToolSource.BUILTIN,
            execution_mode=ToolExecutionMode.LOCAL,
        ),
        ToolContract(
            name=BuiltinToolName.ANALYZE_IMAGE,
            description="Tiền xử lý ảnh an toàn (chống SSRF, xác thực định dạng MIME, nén sang data URI và tạo placeholder lịch sử).",
            input_schema={
                "type": "object",
                "properties": {
                    "image_url": {"type": "string", "description": "URL ảnh công khai hoặc data URI"},
                    "prompt": {"type": "string", "description": "Yêu cầu phân tích ảnh"},
                },
                "required": ["image_url"],
            },
            access_level=ToolAccessLevel.READ,
            source=ToolSource.BUILTIN,
            execution_mode=ToolExecutionMode.LOCAL,
        ),
        ToolContract(
            name=BuiltinToolName.SEARCH_RAG,
            description="Tìm kiếm tri thức nội bộ từ RAGFlow theo đúng phạm vi project/tenant (có chitchat guardrail và cache).",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Câu hỏi hoặc từ khóa tìm kiếm trong tài liệu tri thức nội bộ"},
                    "dataset_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Danh sách dataset ID tùy chọn (tự động lọc theo quyền tenant)",
                    },
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 50, "description": "Số chunk tối đa"},
                },
                "required": ["query"],
            },
            access_level=ToolAccessLevel.READ,
            source=ToolSource.BUILTIN,
            execution_mode=ToolExecutionMode.LOCAL,
        ),
    ]


class BuiltinToolExecutor:
    #//- bộ thực thi cho các tool built-in chuẩn của agent-server
    def __init__(
        self,
        http_client: BaseToolHttpClient | None = None,
        knowledge_client: KnowledgeClient | None = None,
        intent_router: IntentRouter | None = None,
    ) -> None:
        self._http_client = http_client
        self._knowledge_client = knowledge_client
        self._intent_router = intent_router

    def _get_async_client(self) -> httpx.AsyncClient | None:
        #//- tái sử dụng pool httpx nếu đã khởi động, tránh tạo connection thừa
        if self._http_client is not None and self._http_client.is_open:
            return self._http_client.get_client()
        return None

    async def execute(
        self,
        contract: ToolContract,
        args: dict[str, Any],
        ctx: ExecutionContext,
        tool_call_id: str | None = None,
    ) -> ToolResult:
        #//- điều phối gọi hàm built-in và chuẩn hóa lỗi theo ToolErrorKind
        started = time.perf_counter()
        client = self._get_async_client()
        try:
            if contract.name == BuiltinToolName.CALCULATE_MATH:
                output = calculate_math(str(args.get("expression") or ""))
            elif contract.name == BuiltinToolName.GET_CURRENT_TIME:
                output = get_current_time(ctx, timezone_name=args.get("timezone"))
            elif contract.name == BuiltinToolName.CALCULATE_RELATIVE_DATE:
                output = calculate_relative_date(
                    ctx,
                    days_offset=int(args.get("days_offset") or 0),
                    weeks_offset=int(args.get("weeks_offset") or 0),
                    hours_offset=int(args.get("hours_offset") or 0),
                    base_date=args.get("base_date"),
                    timezone_name=args.get("timezone"),
                )
            elif contract.name == BuiltinToolName.SEARCH_WEB:
                output = await search_web(
                    str(args.get("query") or ""),
                    max_results=int(args.get("max_results") or 5),
                    http_client=client,
                    timeout_seconds=contract.timeout_seconds,
                )
            elif contract.name == BuiltinToolName.FETCH_WEB_PAGE:
                output = await fetch_web_page(
                    str(args.get("url") or ""),
                    http_client=client,
                    max_chars=int(args.get("max_chars") or 12000),
                    timeout_seconds=contract.timeout_seconds,
                )
            elif contract.name == BuiltinToolName.ANALYZE_IMAGE:
                output = await analyze_image(
                    str(args.get("image_url") or args.get("url") or ""),
                    prompt=str(args.get("prompt") or "Mô tả ngắn gọn nội dung chính của ảnh này."),
                    http_client=client,
                    timeout_seconds=contract.timeout_seconds,
                )
            elif contract.name == BuiltinToolName.SEARCH_RAG:
                raw_ds = args.get("dataset_ids")
                ds_ids = [str(item) for item in raw_ds] if isinstance(raw_ds, list) else None
                raw_top_k = args.get("top_k")
                top_k = int(raw_top_k) if raw_top_k is not None else None
                output = await search_rag(
                    str(args.get("query") or ""),
                    ctx,
                    knowledge_client=self._knowledge_client,
                    dataset_ids=ds_ids,
                    top_k=top_k,
                    intent_router=self._intent_router,
                )
            else:
                return ToolResult(
                    ok=False,
                    tool_name=contract.name,
                    error=f"builtin tool chưa được hỗ trợ: {contract.name}",
                    error_kind="not_found",
                    latency_ms=round((time.perf_counter() - started) * 1000, 2),
                    tool_call_id=tool_call_id,
                )

            return ToolResult(
                ok=True,
                tool_name=contract.name,
                output=output,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )
        except SSRFBlockedError as exc:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=str(exc),
                error_kind="ssrf_blocked",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )
        except ValueError as exc:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=str(exc),
                error_kind="validation_error",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )
        except httpx.TimeoutException as exc:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=f"timeout khi gọi tool {contract.name}: {exc}",
                error_kind="timeout",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=str(exc),
                error_kind="execution_error",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )


def register_builtin_tools(
    registry: ToolRegistry,
    *,
    http_client: BaseToolHttpClient | None = None,
    knowledge_client: KnowledgeClient | None = None,
    intent_router: IntentRouter | None = None,
) -> BuiltinToolExecutor:
    #//- đăng ký executor builtin và toàn bộ contract vào ToolRegistry
    executor = BuiltinToolExecutor(
        http_client=http_client,
        knowledge_client=knowledge_client,
        intent_router=intent_router,
    )
    registry.register_executor(ToolSource.BUILTIN, executor)
    for contract in get_builtin_tool_contracts():
        registry.register_tool(contract)
    return executor
