#//- kiểm thử đơn vị cho InMemoryTraceStore và format_step_info
from app.core.schemas import ToolMetadata
from app.observability import InMemoryTraceStore, TraceRecord, format_step_info


def test_format_step_info_prefers_redis_tool_metadata() -> None:
    #//- ưu tiên tên và mô tả tool đọc từ metadata redis nếu khớp step_name
    tools = {
        "lookup_order": ToolMetadata(
            id="lookup_order",
            name="Tra cứu đơn hàng",
            description="Lấy trạng thái đơn hàng theo mã.",
        )
    }
    display, desc = format_step_info("lookup_order", tools_by_id=tools)
    assert display == "Tra cứu đơn hàng"
    assert desc == "Lấy trạng thái đơn hàng theo mã."

    #//- fallback nhãn mặc định cho step lõi của runtime
    default_display, default_desc = format_step_info("resolve_agent")
    assert "agent" in default_display.lower()
    assert default_desc


def test_in_memory_trace_store_ring_buffer_and_filters() -> None:
    #//- kiểm tra giới hạn ring buffer và bộ lọc theo project_code/tenant_id
    store = InMemoryTraceStore(max_records=3)
    for i in range(4):
        store.add(
            TraceRecord(
                trace_id=f"t{i}",
                session_id=f"s{i}",
                project_code="proj_a" if i % 2 == 0 else "proj_b",
                tenant_id="loc_01" if i == 2 else "default",
                user_message=f"msg {i}",
            )
        )

    assert store.get_by_trace_id("t0") is None
    assert store.get_by_trace_id("t3") is not None
    recent = store.list_recent(limit=10)
    assert [r.trace_id for r in recent] == ["t3", "t2", "t1"]

    proj_a_loc = store.list_recent(project_code="proj_a", tenant_id="loc_01")
    assert [r.trace_id for r in proj_a_loc] == ["t2"]
