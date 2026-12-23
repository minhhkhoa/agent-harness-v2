#//- kiểm thử unit intent router 3 tầng đa ngôn ngữ, dialogue state và hiệu năng < 15ms (slice 5.2)
import time

from app.core.context import ExecutionContext
from app.core.schemas import RolePolicy
from app.routing.bm25 import BM25ToolIndex, extract_tool_vocab
from app.routing.intent_router import IntentRouter, resolve_tool_routing_role
from app.routing.schemas import DialogueContext, LocaleRules
from app.routing.text_utils import detect_generic_entity, extract_active_clauses, get_default_locale_rules, strip_accents
from app.tools.contract import ToolContract


def _ctx(*, role_code: str | None = None, is_staff: bool = False) -> ExecutionContext:
    #//- tạo ExecutionContext mẫu cho test router
    return ExecutionContext(
        project_code="demo",
        tenant_id="default",
        role_code=role_code,
        is_staff=is_staff,
    )


def _sample_tools() -> list[ToolContract]:
    #//- tạo danh sách tool mẫu mang tính tổng quát để kiểm thử vocab/bm25 động
    return [
        ToolContract(
            tool_id="t1",
            name="create_booking",
            description="tạo lịch hẹn mới cho khách hàng theo ngày giờ",
            input_schema={"type": "object", "properties": {"date": {"description": "ngày hẹn"}}},
            access_level="write",
        ),
        ToolContract(
            tool_id="t2",
            name="cancel_booking",
            description="hủy lịch hẹn đã đặt trước đó",
            access_level="destructive",
        ),
        ToolContract(
            tool_id="t3",
            name="lookup_order",
            description="tra cứu trạng thái đơn hàng theo mã đơn",
            access_level="read",
        ),
        ToolContract(
            tool_id="t4",
            name="fetch_web_page",
            description="đọc nội dung từ đường dẫn url trên web",
            access_level="read",
        ),
    ]


def test_resolve_tool_routing_role_maps_to_access_level() -> None:
    #//- role tùy ý của dịch vụ ngoài phải quy về đúng 3 bậc PUBLIC/INTERNAL/ADMIN
    policy = RolePolicy(
        admin_roles=["owner", "admin"],
        internal_roles=["staff"],
        role_tool_access={"cashier": ["read", "write"], "super_mod": ["read", "write", "destructive"]},
    )
    assert resolve_tool_routing_role(_ctx(role_code="guest"), policy) == "PUBLIC"
    assert resolve_tool_routing_role(_ctx(role_code="staff"), policy) == "INTERNAL"
    assert resolve_tool_routing_role(_ctx(role_code="cashier"), policy) == "INTERNAL"
    assert resolve_tool_routing_role(_ctx(role_code="owner"), policy) == "ADMIN"
    assert resolve_tool_routing_role(_ctx(role_code="super_mod"), policy) == "ADMIN"
    #//- khi đã có internal_roles mà rơi role_code thì is_staff không được nâng lên INTERNAL
    assert resolve_tool_routing_role(_ctx(role_code=None, is_staff=True), policy) == "PUBLIC"
    #//- khi chưa cấu hình internal_roles thì is_staff mới fallback lên INTERNAL
    assert resolve_tool_routing_role(_ctx(role_code=None, is_staff=True), RolePolicy()) == "INTERNAL"


def test_multilingual_strip_accents_negation_and_entities() -> None:
    #//- kiểm tra bỏ dấu, tách mệnh đề phủ định (vi & en) và nhận diện entity kỹ thuật chung
    assert strip_accents("Đặt lịch hôm nay") == "Dat lich hom nay"
    rules = get_default_locale_rules("vi")
    assert extract_active_clauses("đừng hủy lịch hẹn, chỉ tra cứu trạng thái đơn hàng", rules) == [
        "chỉ tra cứu trạng thái đơn hàng"
    ]
    en_rules = get_default_locale_rules("en")
    assert extract_active_clauses("don't cancel the booking, check the order status", en_rules) == [
        "check the order status"
    ]
    entities = detect_generic_entity("Xem https://example.com gửi tới a@b.com ngày 2026-12-25 mã ORD-123")
    assert "url:https://example.com" in entities
    assert "email:a@b.com" in entities
    assert "date:2026-12-25" in entities
    assert "id:ORD-123" in entities


def test_all_seven_intents_routing() -> None:
    #//- kiểm tra đầy đủ 7 nhóm intent chuẩn của harness
    router = IntentRouter()
    tools = _sample_tools()
    ctx = _ctx(role_code="staff")

    assert router.route("Xin chào bạn", ctx=ctx, tools=tools).intent == "CHITCHAT"
    assert router.route("hello there", ctx=ctx, tools=tools).intent == "CHITCHAT"
    assert router.route("Tính 125 * 8 + 20", ctx=ctx, tools=tools).intent == "MATH"
    assert router.route("Hôm nay là thứ mấy?", ctx=ctx, tools=tools).intent == "DATE"
    assert router.route("Chính sách hoàn tiền như thế nào?", ctx=ctx, tools=tools).intent == "KNOWLEDGE"
    assert router.route("phân tích bức ảnh này giúp tôi", ctx=ctx, tools=tools).intent == "IMAGE_ANALYSIS"
    assert (
        router.route("kiểm tra", ctx=ctx, tools=tools, dialogue=DialogueContext(has_image=True)).intent
        == "IMAGE_ANALYSIS"
    )
    action_decision = router.route("Tạo lịch hẹn cho tôi", ctx=ctx, tools=tools)
    assert action_decision.intent == "ACTION"
    assert action_decision.tool_scores[0].tool_name == "create_booking"

    #//- đa ý định: vừa có ảnh vừa gọi tool đặt lịch -> COMPLEX
    complex_decision = router.route(
        "Xem ảnh này rồi tạo lịch hẹn mới",
        ctx=ctx,
        tools=tools,
        dialogue=DialogueContext(has_image=True),
    )
    assert complex_decision.intent == "COMPLEX"
    assert complex_decision.matched_layer in ("regex", "bm25")


def test_negation_prevents_selecting_cancelled_tool() -> None:
    #//- mệnh đề phủ định "đừng hủy lịch" phải bị loại trước khi chấm điểm bm25
    router = IntentRouter()
    decision = router.route(
        "đừng hủy lịch hẹn, chỉ tra cứu trạng thái đơn hàng",
        ctx=_ctx(role_code="staff"),
        tools=_sample_tools(),
    )
    assert decision.intent == "ACTION"
    assert decision.tool_scores[0].tool_name == "lookup_order"
    assert all(item.tool_name != "cancel_booking" for item in decision.tool_scores)


def test_dialogue_state_pending_confirmation_avoids_chitchat() -> None:
    #//- câu ngắn "ok"/"yes" khi đang chờ xác nhận phải nối tiếp intent trước thay vì CHITCHAT
    router = IntentRouter()
    dialogue = DialogueContext(
        last_assistant_message="Bạn có chắc chắn muốn xác nhận thao tác này không?",
        last_intent="ACTION",
    )
    decision = router.route("ok", ctx=_ctx(role_code="staff"), tools=_sample_tools(), dialogue=dialogue)
    assert decision.intent == "ACTION"
    assert decision.matched_layer == "dialogue_state"


def test_inquiry_dominance_over_tool_match() -> None:
    #//- câu hỏi thăm về việc hủy lịch phải được phân loại là KNOWLEDGE thay vì ACTION
    router = IntentRouter()
    decision = router.route(
        "Hủy lịch hẹn có mất phí không?",
        ctx=_ctx(role_code="guest"),
        tools=_sample_tools(),
    )
    assert decision.intent == "KNOWLEDGE"


def test_out_of_scope_returns_low_confidence_fallback() -> None:
    #//- câu không khớp tool/regex của dự án phải báo trung thực confidence thấp và layer fallback
    router = IntentRouter()
    decision = router.route("Viết giúp tôi một bài thơ lục bát về mùa thu", ctx=_ctx(), tools=_sample_tools())
    assert decision.matched_layer == "fallback"
    assert decision.confidence < 0.4


def test_vocab_and_bm25_isolated_by_tool_list() -> None:
    #//- vocab trích động chỉ chứa từ của tool được truyền vào, không rò từ vựng ngoài
    tools_a = [ToolContract(tool_id="a1", name="search_catalog", description="tìm sản phẩm trong kho")]
    vocab_a = extract_tool_vocab(tools_a, do_strip_accents=True)
    assert "catalog" in vocab_a
    assert "booking" not in vocab_a
    assert BM25ToolIndex(tools_a).score("tìm sản phẩm")[0].tool_name == "search_catalog"


def test_custom_locale_rules_override() -> None:
    #//- hỗ trợ truyền LocaleRules tùy biến cho ngôn ngữ khác ngoài vi/en
    custom_rules = LocaleRules(
        locale="ja",
        strip_accents=False,
        chitchat_patterns=[r"^こんにちは$"],
    )
    router = IntentRouter()
    assert router.route("こんにちは", ctx=_ctx(), locale_rules=custom_rules).intent == "CHITCHAT"


def test_date_entities_not_misclassified_as_math_or_complex() -> None:
    #//- đảm bảo ngày 25/12 không bị nhầm thành MATH và câu action có thời gian tương đối không bị đẩy thành COMPLEX
    router = IntentRouter()
    tools = _sample_tools()
    ctx = _ctx(role_code="staff")

    assert router.route("Ngày 25/12", ctx=ctx, tools=tools).intent == "DATE"
    order_check = router.route("Kiểm tra đơn ngày 25/12", ctx=ctx, tools=tools)
    assert order_check.intent == "ACTION"
    assert order_check.tool_scores[0].tool_name == "lookup_order"

    book_tomorrow = router.route("Tạo lịch hẹn ngày mai", ctx=ctx, tools=tools)
    assert book_tomorrow.intent == "ACTION"
    assert book_tomorrow.tool_scores[0].tool_name == "create_booking"


def test_multilingual_unaccented_vi_and_english_intents() -> None:
    #//- kiểm tra đủ các nhóm intent với tiếng việt không dấu và tiếng anh (kèm camelCase/tool_id)
    router = IntentRouter()
    tools = _sample_tools() + [
        ToolContract(
            tool_id="check_device_serial_status",
            name="Tra cứu trạng thái thiết bị",
            description="Kiểm tra bảo hành sản phẩm",
            input_schema={"type": "object", "properties": {"serialNumber": {"description": "mã serial"}}},
            access_level="read",
        )
    ]
    ctx = _ctx(role_code="staff")
    en_rules = get_default_locale_rules("en")

    #//- tiếng việt không dấu
    assert router.route("xin chao", ctx=ctx, tools=tools).intent == "CHITCHAT"
    assert router.route("tinh toan 100 + 50", ctx=ctx, tools=tools).intent == "MATH"
    assert router.route("ngay mai la thu may", ctx=ctx, tools=tools).intent == "DATE"
    assert router.route("chinh sach hoan tien nhu the nao", ctx=ctx, tools=tools).intent == "KNOWLEDGE"
    assert router.route("tao lich hen ngay mai", ctx=ctx, tools=tools).intent == "ACTION"
    assert router.route("phan tich hinh anh nay", ctx=ctx, tools=tools).intent == "IMAGE_ANALYSIS"

    #//- tiếng anh
    assert router.route("thanks a lot", ctx=ctx, tools=tools, locale_rules=en_rules).intent == "CHITCHAT"
    assert router.route("calculate 25 * 4", ctx=ctx, tools=tools, locale_rules=en_rules).intent == "MATH"
    assert router.route("what day is tomorrow?", ctx=ctx, tools=tools, locale_rules=en_rules).intent == "DATE"
    assert router.route("what is your refund policy?", ctx=ctx, tools=tools, locale_rules=en_rules).intent == "KNOWLEDGE"
    assert router.route("analyze this screenshot", ctx=ctx, tools=tools, locale_rules=en_rules).intent == "IMAGE_ANALYSIS"

    #//- kiểm tra tách camelCase (serialNumber) và index cả tool.resolved_id
    serial_res = router.route("check device serial number", ctx=ctx, tools=tools, locale_rules=en_rules)
    assert serial_res.intent == "ACTION"
    assert serial_res.tool_scores[0].tool_name == "Tra cứu trạng thái thiết bị"


def test_router_latency_under_15ms() -> None:
    #//- đảm bảo latency trung bình và tối đa của router dưới ngưỡng nghiệm thu 15ms/câu
    router = IntentRouter()
    tools = _sample_tools()
    ctx = _ctx(role_code="staff")
    samples = [
        "Xin chào bạn",
        "Tính 450 * 0.15",
        "Ngày mai là ngày bao nhiêu?",
        "Tạo lịch hẹn ngày 2026-12-26",
        "Đừng hủy lịch, kiểm tra đơn hàng ORD-999",
        "Chính sách bảo hành như thế nào?",
        "Xem link https://example.com/help",
    ]
    start = time.perf_counter()
    for text in samples * 20:
        res = router.route(text, ctx=ctx, tools=tools)
        assert res.latency_ms < 15.0
    avg_ms = ((time.perf_counter() - start) * 1000.0) / (len(samples) * 20)
    assert avg_ms < 15.0
