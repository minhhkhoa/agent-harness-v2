#//- định nghĩa 3 virtual worker built-in (web_researcher, analyst, image_analyst) với context isolation và trả StructuredHandoff (slice 7.3)
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.core.context import ExecutionContext
from app.llm.contract import LLMGateway
from app.runtime.graph_schemas import StructuredHandoff
from app.runtime.handoff import compress_tool_output
from app.tools.builtin.executor import get_builtin_tool_contracts
from app.tools.contract import ToolContract, ToolResult

#//- hàm thực thi tool bất đồng bộ được tiêm vào để dùng lại ToolRegistry hoặc mock trong unit test
ToolRunnerFn = Callable[
    [str, dict[str, Any], ExecutionContext],
    Awaitable[ToolResult],
]


@dataclass(frozen=True)
class VirtualWorkerSpec:
    #//- đặc tả bất biến của 1 virtual worker built-in
    name: str
    description: str
    system_prompt: str
    tool_names: tuple[str, ...]


#//- danh sách 3 virtual worker built-in chuẩn của hệ thống
BUILTIN_WORKER_SPECS: dict[str, VirtualWorkerSpec] = {
    "web_researcher": VirtualWorkerSpec(
        name="web_researcher",
        description="Tìm kiếm và trích xuất thông tin thời gian thực từ web công khai.",
        system_prompt=(
            "Bạn là chuyên viên nghiên cứu web (web_researcher). "
            "Chỉ xử lý đúng nhiệm vụ được giao, dùng search_web hoặc fetch_web_page khi cần "
            "và trả về tóm tắt ngắn gọn, chính xác kèm nguồn dữ liệu."
        ),
        tool_names=("search_web", "fetch_web_page"),
    ),
    "analyst": VirtualWorkerSpec(
        name="analyst",
        description="Tính toán biểu thức toán học an toàn và xử lý ngày giờ theo múi giờ động.",
        system_prompt=(
            "Bạn là chuyên viên phân tích và tính toán (analyst). "
            "Dùng calculate_math, get_current_time hoặc calculate_relative_date khi cần "
            "và trả về kết quả rõ ràng, súc tích."
        ),
        tool_names=("calculate_math", "get_current_time", "calculate_relative_date"),
    ),
    "image_analyst": VirtualWorkerSpec(
        name="image_analyst",
        description="Tiền xử lý và phân tích nội dung hình ảnh an toàn (chống SSRF).",
        system_prompt=(
            "Bạn là chuyên viên phân tích hình ảnh (image_analyst). "
            "Dùng analyze_image để tiền xử lý ảnh an toàn và mô tả ngắn gọn các thông tin quan trọng."
        ),
        tool_names=("analyze_image",),
    ),
}


def get_virtual_worker_spec(worker_name: str) -> VirtualWorkerSpec | None:
    #//- lấy đặc tả của virtual worker built-in theo tên
    return BUILTIN_WORKER_SPECS.get((worker_name or "").strip())


def list_virtual_worker_specs() -> list[VirtualWorkerSpec]:
    #//- trả về toàn bộ đặc tả của 3 virtual worker built-in
    return list(BUILTIN_WORKER_SPECS.values())


def _tool_contract_to_openai_schema(contract: ToolContract) -> dict[str, Any]:
    #//- chuyển đổi ToolContract sang schema function calling chuẩn openai
    return {
        "type": "function",
        "function": {
            "name": contract.name,
            "description": contract.description,
            "parameters": contract.input_schema or {"type": "object", "properties": {}},
        },
    }


def _select_worker_tools(
    spec: VirtualWorkerSpec,
    disabled_tools: frozenset[str] | None = None,
) -> list[ToolContract]:
    #//- lọc đúng tập built-in tool thuộc phạm vi được phép của worker và bỏ qua các tool bị tắt
    allowed = set(spec.tool_names)
    blocked = disabled_tools or frozenset()
    return [c for c in get_builtin_tool_contracts() if c.name in allowed and c.name not in blocked]


async def run_virtual_worker(
    *,
    worker_name: str,
    task: str,
    ctx: ExecutionContext,
    llm_gateway: LLMGateway,
    tool_runner: ToolRunnerFn,
    from_agent: str = "supervisor",
    task_context: str | None = None,
    max_tool_output_chars: int = 2000,
    disabled_tools: frozenset[str] | None = None,
) -> StructuredHandoff:
    #//- chạy 1 virtual worker trong context cô lập hoàn toàn và trả về StructuredHandoff json
    spec = get_virtual_worker_spec(worker_name)
    if spec is None:
        return StructuredHandoff(
            from_agent=from_agent,
            to_agent=worker_name or "unknown_worker",
            task=task or "unknown_task",
            status="error",
            error=f"virtual worker '{worker_name}' not found",
        )

    clean_task = (task or "").strip()
    if not clean_task:
        return StructuredHandoff(
            from_agent=from_agent,
            to_agent=spec.name,
            task="(empty)",
            status="error",
            error="task must not be empty",
        )

    worker_tools = _select_worker_tools(spec, disabled_tools=disabled_tools)
    allowed_tool_names = {tool.name for tool in worker_tools}
    openai_tools = [_tool_contract_to_openai_schema(tool) for tool in worker_tools]

    #//- dựng danh sách messages mới tinh để cô lập tuyệt đối khỏi lịch sử hội thoại dài ở bên ngoài
    user_content = clean_task
    if task_context and task_context.strip():
        user_content = f"Nhiệm vụ:\n{clean_task}\n\nNgữ cảnh bổ sung:\n{task_context.strip()}"

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": spec.system_prompt},
        {"role": "user", "content": user_content},
    ]

    try:
        first_response = await llm_gateway.invoke(
            messages=messages,
            tools=openai_tools or None,
            context=ctx,
            feature=spec.name,
        )
    except Exception as exc:
        return StructuredHandoff(
            from_agent=from_agent,
            to_agent=spec.name,
            task=clean_task,
            status="error",
            error=f"worker llm failed: {type(exc).__name__}: {exc}",
        )

    #//- nếu llm trả thẳng nội dung không gọi tool thì hoàn tất ngay trong 1 lượt
    if not first_response.tool_calls:
        return StructuredHandoff(
            from_agent=from_agent,
            to_agent=spec.name,
            task=clean_task,
            result_summary=compress_tool_output(first_response.content, max_chars=max_tool_output_chars),
            status="success",
            selected_tools=[],
            metadata={"model": first_response.model, "llm_calls": 1},
        )

    #//- thực thi các tool call trong phạm vi worker; gặp lỗi thì dừng ngay lượt (anti-loop)
    used_tools: list[str] = []
    tool_messages: list[dict[str, Any]] = []
    assistant_tool_calls: list[dict[str, Any]] = []

    for tc in first_response.tool_calls:
        if tc.name not in allowed_tool_names:
            return StructuredHandoff(
                from_agent=from_agent,
                to_agent=spec.name,
                task=clean_task,
                status="denied",
                selected_tools=used_tools,
                error=f"tool '{tc.name}' is not permitted for worker '{spec.name}'",
            )

        used_tools.append(tc.name)
        assistant_tool_calls.append(
            {
                "id": tc.id or f"call_{tc.name}",
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                },
            }
        )

        try:
            tool_result = await tool_runner(tc.name, tc.arguments, ctx)
        except Exception as exc:
            return StructuredHandoff(
                from_agent=from_agent,
                to_agent=spec.name,
                task=clean_task,
                status="error",
                selected_tools=used_tools,
                error=f"tool '{tc.name}' exception: {type(exc).__name__}: {exc}",
            )

        if not tool_result.ok:
            #//- nếu tool bị chốt hitl tạm dừng thì chuyển thẳng handoff sang pending_approval kèm dữ liệu duyệt
            pending_meta = tool_result.metadata.get("pending_approval")
            if isinstance(pending_meta, dict):
                return StructuredHandoff(
                    from_agent=from_agent,
                    to_agent=spec.name,
                    task=clean_task,
                    status="pending_approval",
                    selected_tools=used_tools,
                    error=tool_result.error,
                    metadata={"pending_approval": pending_meta},
                )
            return StructuredHandoff(
                from_agent=from_agent,
                to_agent=spec.name,
                task=clean_task,
                status="error",
                selected_tools=used_tools,
                error=compress_tool_output(
                    tool_result.error or f"tool '{tc.name}' failed ({tool_result.error_kind})",
                    max_chars=500,
                ),
                metadata={"error_kind": tool_result.error_kind, "status_code": tool_result.status_code},
            )

        compressed = compress_tool_output(tool_result.output, max_chars=max_tool_output_chars)
        tool_messages.append(
            {
                "role": "tool",
                "tool_call_id": tc.id or f"call_{tc.name}",
                "name": tc.name,
                "content": compressed,
            }
        )

    #//- gọi llm đúng 1 lần cuối để tổng hợp kết quả tool đã nén (không lặp gọi tool nữa)
    synthesis_messages = list(messages)
    synthesis_messages.append(
        {
            "role": "assistant",
            "content": first_response.content or "",
            "tool_calls": assistant_tool_calls,
        }
    )
    synthesis_messages.extend(tool_messages)

    try:
        final_response = await llm_gateway.invoke(
            messages=synthesis_messages,
            tools=None,
            context=ctx,
            feature=spec.name,
        )
    except Exception as exc:
        return StructuredHandoff(
            from_agent=from_agent,
            to_agent=spec.name,
            task=clean_task,
            status="error",
            selected_tools=used_tools,
            error=f"worker synthesis failed: {type(exc).__name__}: {exc}",
        )

    return StructuredHandoff(
        from_agent=from_agent,
        to_agent=spec.name,
        task=clean_task,
        result_summary=compress_tool_output(final_response.content, max_chars=max_tool_output_chars),
        status="success",
        selected_tools=used_tools,
        metadata={"model": final_response.model, "llm_calls": 2},
    )
