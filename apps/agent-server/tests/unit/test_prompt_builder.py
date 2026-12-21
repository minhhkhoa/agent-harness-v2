#//- kiểm thử đơn vị cho PromptBuilder, channel persona và chuyển đổi múi giờ cấu hình động
from datetime import datetime, timezone

from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata
from app.prompts import DEFAULT_CHANNEL_PERSONAS, PromptBuilder, PromptBuildInput


def test_prompt_builder_renders_core_context_and_dynamic_timezone() -> None:
    #//- xác nhận utc được quy đổi đúng sang múi giờ truyền vào hoặc default_timezone từ env
    builder = PromptBuilder(default_timezone="Asia/Ho_Chi_Minh")
    utc_time = datetime(2026, 5, 10, 17, 30, 0, tzinfo=timezone.utc)
    result = builder.build(
        PromptBuildInput(
            agent_name="Trợ lý Điều phối",
            agent_description="Hỗ trợ xử lý yêu cầu nội bộ",
            system_prompt="Luôn trả lời ngắn gọn, trung thực.",
            project_code="proj_alpha",
            tenant_id="loc_01",
            channel="web",
            extra_instructions=["Ưu tiên tiếng Việt có dấu."],
            now=utc_time,
        )
    )

    assert "Trợ lý Điều phối" in result
    assert "Hỗ trợ xử lý yêu cầu nội bộ" in result
    assert "proj_alpha" in result
    assert "loc_01" in result
    assert "web" in result
    assert "Asia/Ho_Chi_Minh" in result
    assert "11/05/2026 00:30:00 (UTC+7)" in result
    assert DEFAULT_CHANNEL_PERSONAS["web"] in result
    assert "Luôn trả lời ngắn gọn, trung thực." in result
    assert "- Ưu tiên tiếng Việt có dấu." in result


def test_prompt_builder_overrides_timezone_from_context_and_fallbacks_safely() -> None:
    #//- xác nhận context.timezone ghi đè default_timezone và fallback utc khi gặp tên múi giờ lỗi
    builder = PromptBuilder(default_timezone="Asia/Ho_Chi_Minh")
    agent = AgentMetadata(id="agent_intl", name="Global Assistant")
    utc_time = datetime(2026, 5, 10, 17, 30, 0, tzinfo=timezone.utc)

    ny_ctx = ExecutionContext(project_code="global", channel="api", timezone="America/New_York")
    ny_prompt = builder.from_agent_and_context(agent, ny_ctx, now=utc_time)
    assert "America/New_York" in ny_prompt
    assert "10/05/2026 13:30:00 (UTC-4)" in ny_prompt

    invalid_ctx = ExecutionContext(project_code="global", channel="api", timezone="Invalid/Zone")
    fallback_prompt = builder.from_agent_and_context(agent, invalid_ctx, now=utc_time)
    assert "Asia/Ho_Chi_Minh" in fallback_prompt
    assert "11/05/2026 00:30:00 (UTC+7)" in fallback_prompt

    utc_builder = PromptBuilder()
    utc_prompt = utc_builder.from_agent_and_context(
        agent,
        ExecutionContext(project_code="global", channel="api"),
        now=utc_time,
    )
    assert "(UTC)" in utc_prompt
    assert "10/05/2026 17:30:00 (UTC+0)" in utc_prompt


def test_prompt_builder_supports_channel_persona_override_and_voice_default() -> None:
    #//- xác nhận channel voice dùng persona mặc định và có thể override từ metadata agent
    builder = PromptBuilder()
    agent = AgentMetadata(
        id="agent_1",
        name="Agent Tổng hợp",
        system_prompt="Chỉ dùng dữ liệu được cung cấp.",
        metadata={
            "channel_personas": {
                "voice": "Đọc chậm rãi, tối đa 2 câu mỗi lượt.",
            }
        },
    )

    voice_ctx = ExecutionContext(project_code="demo", tenant_id="default", channel="voice")
    voice_prompt = builder.from_agent_and_context(agent, voice_ctx)
    assert "Đọc chậm rãi, tối đa 2 câu mỗi lượt." in voice_prompt

    unknown_ctx = ExecutionContext(project_code="demo", tenant_id="default", channel="custom_kiosk")
    fallback_prompt = builder.from_agent_and_context(agent, unknown_ctx)
    assert DEFAULT_CHANNEL_PERSONAS["api"] in fallback_prompt


def test_prompt_builder_collapses_blank_lines_when_optional_fields_empty() -> None:
    #//- không để thừa block rỗng hoặc nhiều dòng trống liên tiếp khi thiếu mô tả/system_prompt
    builder = PromptBuilder()
    result = builder.build(
        PromptBuildInput(
            agent_name="Agent Tối giản",
            project_code="demo",
            tenant_id="default",
            channel="api",
        )
    )

    assert "\n\n\n" not in result
    assert "<agent_instructions>" in result
    assert "<security_and_privacy>" in result
    assert "<zero_hallucination_rules>" in result
    assert "Mô tả vai trò:" not in result
    assert "<agent_specific_instructions>" not in result
    assert "<extra_instructions>" not in result


def test_prompt_template_stays_domain_agnostic_and_avoids_future_slice_terms() -> None:
    #//- đảm bảo template không hardcode domain nghiệp vụ hay cơ chế tool/handoff chưa có ở slice 2
    builder = PromptBuilder()
    rendered = builder.build(
        PromptBuildInput(
            agent_name="Generic Assistant",
            project_code="demo",
            channel="voice",
        )
    ).lower()

    for forbidden in ("nail", "salon", "spa", "clinic", "hotel", "transfer_to_", "search_rag"):
        assert forbidden not in rendered
    assert "1–3 câu ngắn" in rendered
