#//- kiểm thử tích hợp dynamic tool filter (5.3) và bước intent_routing trong ExecutionPipeline
import pytest

from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, EcosystemResponse, RolePolicy, ToolMetadata
from app.llm.contract import LLMResponse
from app.routing import DynamicToolFilter
from app.runtime.pipeline import ExecutionPipeline
from app.runtime.schemas import ChatRequest
from app.tools.contract import ToolContract


def _ctx(*, role_code: str | None = None, is_staff: bool = False) -> ExecutionContext:
    #//- tạo context test
    return ExecutionContext(
        project_code="demo",
        tenant_id="default",
        role_code=role_code,
        is_staff=is_staff,
    )


def _policy() -> RolePolicy:
    #//- tạo role_policy chuẩn cho test filter
    return RolePolicy(
        admin_roles=["admin"],
        internal_roles=["staff"],
        role_tool_access={"cashier": ["read", "write"]},
    )


def _tools() -> list[ToolContract]:
    #//- tập tool mô phỏng thực tế (gồm built-in + tool read/write/destructive kiểu nail_salon & zofi)
    return [
        ToolContract(tool_id="b1", name="calculate_math", description="tính toán biểu thức số học", access_level="read"),
        ToolContract(tool_id="b2", name="get_current_time", description="lấy ngày giờ hiện tại", access_level="read"),
        ToolContract(tool_id="b3", name="analyze_image", description="phân tích nội dung hình ảnh", access_level="read"),
        ToolContract(tool_id="b4", name="fetch_web_page", description="đọc nội dung từ đường dẫn url", access_level="read"),
        ToolContract(
            tool_id="apx_search_faq",
            name="FAQ and policies",
            description="Searches FAQ and policies: cancelling, deposits, warranty, refund",
            access_level="read",
        ),
        ToolContract(
            tool_id="apx_get_salon_info",
            name="Salon information",
            description="Gets opening hours, location, and today's date and time",
            access_level="read",
        ),
        ToolContract(
            tool_id="apx_book_appointment",
            name="Book appointment",
            description="Creates a real appointment booking for a date and time",
            access_level="write",
        ),
        ToolContract(
            tool_id="delete_booking",
            name="Delete booking",
            description="Permanently deletes an appointment booking record",
            access_level="destructive",
        ),
    ]


def test_rbac_runs_before_router_and_blocks_sensitive_tools() -> None:
    #//- user quyền guest không được thấy write/destructive kể cả trong tool_scores lẫn selected_tools
    tool_filter = DynamicToolFilter()
    decision, result = tool_filter.filter(
        "delete appointment booking now",
        ctx=_ctx(role_code="guest"),
        tools=_tools(),
        role_policy=_policy(),
    )
    assert "Book appointment" not in result.allowed_tools
    assert "Delete booking" not in result.allowed_tools
    assert "Book appointment" not in result.selected_tools
    assert "Delete booking" not in result.selected_tools
    assert all(s.tool_name not in ("Book appointment", "Delete booking") for s in decision.tool_scores)
    assert result.denied_tools == {
        "Book appointment": "write_requires_internal_or_admin",
        "Delete booking": "destructive_requires_admin",
    }


def test_filter_policies_across_intents() -> None:
    #//- kiểm tra chính sách chọn tool cho từng nhóm intent
    tool_filter = DynamicToolFilter()
    tools = _tools()
    policy = _policy()
    staff = _ctx(role_code="staff", is_staff=True)
    admin = _ctx(role_code="admin", is_staff=True)

    #//- CHITCHAT -> 0 tool
    dec, res = tool_filter.filter("Xin chào bạn", ctx=staff, tools=tools, role_policy=policy)
    assert dec.intent == "CHITCHAT"
    assert res.selected_tools == []

    #//- MATH -> ưu tiên calculate_math
    dec, res = tool_filter.filter("Tính 100 * 15%", ctx=staff, tools=tools, role_policy=policy)
    assert dec.intent == "MATH"
    assert "calculate_math" in res.selected_tools

    #//- DATE -> giữ get_current_time và có thể kèm tool read khớp bm25 (không kéo tool write)
    dec, res = tool_filter.filter("Hôm nay là ngày mấy?", ctx=staff, tools=tools, role_policy=policy)
    assert dec.intent == "DATE"
    assert "get_current_time" in res.selected_tools
    assert "Book appointment" not in res.selected_tools

    #//- KNOWLEDGE -> chỉ giữ built-in knowledge + tool read khớp bm25, chặn tool ghi/xóa
    dec, res = tool_filter.filter("What is your refund policy?", ctx=admin, tools=tools, role_policy=policy)
    assert dec.intent == "KNOWLEDGE"
    assert "FAQ and policies" in res.selected_tools
    assert "Book appointment" not in res.selected_tools
    assert "Delete booking" not in res.selected_tools

    #//- ACTION -> chọn top-k khớp bm25 theo quyền admin
    dec, res = tool_filter.filter("Please book appointment tomorrow", ctx=admin, tools=tools, role_policy=policy)
    assert dec.intent == "ACTION"
    assert "Book appointment" in res.selected_tools

    #//- fallback confidence thấp -> giữ tập allowed an toàn thay vì trả rỗng
    dec, res = tool_filter.filter("viết giúp tôi một bài thơ lục bát", ctx=staff, tools=tools, role_policy=policy)
    assert dec.matched_layer == "fallback"
    assert dec.confidence < 0.4
    assert len(res.selected_tools) > 0
    assert res.reason == "low_confidence_fallback_keep_allowed"


class _FakeRegistry:
    #//- registry giả lập cho test tích hợp nhẹ với ExecutionPipeline
    def __init__(self, ecosystem: EcosystemResponse) -> None:
        self._ecosystem = ecosystem

    async def get_ecosystem(self, project_code: str, tenant_id: str) -> EcosystemResponse:
        return self._ecosystem


class _FakeLLMGateway:
    #//- llm gateway giả lập trả câu trả lời tĩnh
    async def invoke(self, messages, tools, context, feature):  # type: ignore[no-untyped-def]
        return LLMResponse(
            content="xin chào",
            model="fake-model",
            tier_name="tier1",
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
        )


@pytest.mark.asyncio
async def test_pipeline_records_intent_routing_step() -> None:
    #//- kiểm tra ExecutionPipeline.run_sync ghi nhận bước intent_routing kèm metadata rbac/filter
    eco = EcosystemResponse(
        project_code="demo",
        tenant_id="default",
        agents=[
            AgentMetadata(
                id="assistant",
                name="Assistant",
                access_level="PUBLIC",
                tool_ids=["t_read", "t_write"],
            )
        ],
        tools=[
            ToolMetadata(id="t_read", name="lookup_order", description="tra cứu đơn hàng", access_level="read"),
            ToolMetadata(id="t_write", name="cancel_order", description="hủy đơn hàng", access_level="write"),
        ],
        rag_datasets=[],
        role_policy=_policy(),
    )
    pipeline = ExecutionPipeline(
        registry=_FakeRegistry(eco),  # type: ignore[arg-type]
        llm_gateway=_FakeLLMGateway(),  # type: ignore[arg-type]
    )
    req = ChatRequest(
        project_code="demo",
        tenant_id="default",
        role_code="guest",
        message="tra cứu đơn hàng",
    )
    resp = await pipeline.run_sync(req)
    routing_steps = [s for s in resp.steps if s.name == "intent_routing"]
    assert len(routing_steps) == 1
    meta = routing_steps[0].metadata
    assert meta["intent"] == "ACTION"
    assert meta["routing_role"] == "PUBLIC"
    assert meta["selected_tools"] == ["lookup_order"]
    assert meta["denied_tools"] == {"cancel_order": "write_requires_internal_or_admin"}
