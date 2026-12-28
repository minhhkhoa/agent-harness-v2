#//- kết hợp rbac tầng tool (5.1) và intent router 3 tầng (5.2) để lọc tool động an toàn
from app.authz.rbac import filter_allowed_tools_with_reasons
from app.core.context import ExecutionContext
from app.core.enums import BuiltinToolName, IntentType, RoutingLayer, ToolAccessLevel
from app.core.schemas import RolePolicy
from app.routing.intent_router import IntentRouter
from app.routing.schemas import DialogueContext, LocaleRules, RoutingDecision, ToolFilterResult
from app.tools.contract import ToolContract

#//- nhóm tên built-in tools tương ứng từng intent thuần kỹ thuật (generic, không phụ thuộc tên miền)
_MATH_BUILTINS = frozenset({BuiltinToolName.CALCULATE_MATH})
_DATE_BUILTINS = frozenset({BuiltinToolName.GET_CURRENT_TIME, BuiltinToolName.CALCULATE_RELATIVE_DATE})
_IMAGE_BUILTINS = frozenset({BuiltinToolName.ANALYZE_IMAGE})
_KNOWLEDGE_BUILTINS = frozenset({BuiltinToolName.SEARCH_RAG, BuiltinToolName.SEARCH_WEB, BuiltinToolName.FETCH_WEB_PAGE})


def _ordered_unique(names: list[str]) -> list[str]:
    #//- giữ thứ tự ưu tiên và loại tên tool trùng lặp
    seen: set[str] = set()
    result: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            result.append(name)
    return result


class DynamicToolFilter:
    #//- điều phối lọc rbac trước -> route intent trên tập tool hợp lệ -> chọn tập tool gọn an toàn
    def __init__(
        self,
        router: IntentRouter | None = None,
        *,
        max_action_tools: int = 5,
        max_fallback_tools: int = 12,
        fallback_confidence_threshold: float = 0.4,
    ) -> None:
        self._router = router or IntentRouter()
        self._max_action_tools = max(1, max_action_tools)
        self._max_fallback_tools = max(1, max_fallback_tools)
        self._fallback_confidence_threshold = fallback_confidence_threshold

    def filter(
        self,
        query: str,
        *,
        ctx: ExecutionContext,
        tools: list[ToolContract],
        role_policy: RolePolicy | None = None,
        dialogue: DialogueContext | None = None,
        locale_rules: LocaleRules | None = None,
    ) -> tuple[RoutingDecision, ToolFilterResult]:
        #//- bước 1: luôn chạy rbac tầng tool trước để router không chấm điểm hay lộ tool bị cấm
        allowed_contracts, denied_reasons = filter_allowed_tools_with_reasons(ctx, tools, role_policy)
        allowed_by_name = {tool.name: tool for tool in allowed_contracts}
        allowed_names = list(allowed_by_name.keys())

        #//- bước 2: phân loại intent bằng router 3 tầng trên chính tập allowed_tools
        decision = self._router.route(
            query,
            ctx=ctx,
            tools=allowed_contracts,
            role_policy=role_policy,
            dialogue=dialogue,
            locale_rules=locale_rules,
            top_k=self._max_action_tools,
        )

        #//- bước 3: áp chính sách chọn tool theo từng intent (mọi tool trả ra luôn nằm trong allowed_tools)
        selected, reason = self._select_tools(decision, allowed_by_name)
        return (
            decision,
            ToolFilterResult(
                selected_tools=selected,
                allowed_tools=allowed_names,
                denied_tools=denied_reasons,
                reason=reason,
            ),
        )

    def _select_tools(
        self,
        decision: RoutingDecision,
        allowed_by_name: dict[str, ToolContract],
    ) -> tuple[list[str], str]:
        #//- ánh xạ intent + độ tin cậy sang danh sách tool gọn nhưng không làm mất tool đúng của dự án
        if not allowed_by_name:
            return [], "no_allowed_tools"

        allowed_names = list(allowed_by_name.keys())
        bm25_names = [item.tool_name for item in decision.tool_scores if item.tool_name in allowed_by_name]

        #//- van an toàn khi câu hỏi mơ hồ hoặc router không chắc chắn
        if decision.matched_layer == RoutingLayer.FALLBACK and decision.confidence < self._fallback_confidence_threshold:
            return allowed_names[: self._max_fallback_tools], "low_confidence_fallback_keep_allowed"

        if decision.intent == IntentType.CHITCHAT:
            return [], "chitchat_zero_tools"

        if decision.intent == IntentType.MATH:
            picked = [n for n in allowed_names if n in _MATH_BUILTINS]
            #//- giữ thêm tool khớp bm25 (vd: tool báo giá/khuyến mãi của dự án) nếu có
            picked.extend(bm25_names[: self._max_action_tools])
            return _ordered_unique(picked), "math_builtins_plus_bm25"

        if decision.intent == IntentType.DATE:
            picked = [n for n in allowed_names if n in _DATE_BUILTINS]
            #//- giữ thêm tool read khớp bm25 (vd: giờ mở cửa / thông tin cơ sở)
            read_matches = [n for n in bm25_names if allowed_by_name[n].access_level == ToolAccessLevel.READ]
            picked.extend(read_matches[: self._max_action_tools])
            return _ordered_unique(picked), "date_builtins_plus_read_bm25"

        if decision.intent == IntentType.IMAGE_ANALYSIS:
            picked = [n for n in allowed_names if n in _IMAGE_BUILTINS]
            picked.extend(bm25_names[: self._max_action_tools])
            return _ordered_unique(picked), "image_builtins_plus_bm25"

        if decision.intent == IntentType.KNOWLEDGE:
            picked = [n for n in allowed_names if n in _KNOWLEDGE_BUILTINS]
            #//- chỉ lấy tool read khi hỏi thông tin/chính sách để tránh gọi nhầm tool ghi/xóa
            read_matches = [n for n in bm25_names if allowed_by_name[n].access_level == ToolAccessLevel.READ]
            picked.extend(read_matches[: self._max_action_tools])
            return _ordered_unique(picked), "knowledge_builtins_plus_read_bm25"

        if decision.intent == IntentType.ACTION:
            if bm25_names:
                return _ordered_unique(bm25_names[: self._max_action_tools]), "action_top_k_bm25"
            #//- trường hợp khớp vocab nhưng không có điểm bm25 -> giữ tập allowed an toàn trong ngưỡng
            return allowed_names[: self._max_fallback_tools], "action_vocab_keep_allowed"

        #//- COMPLEX: ưu tiên tool khớp bm25 lên trước nhưng vẫn giữ rộng trong ngưỡng max_fallback_tools
        prioritized = _ordered_unique([*bm25_names, *allowed_names])
        return prioritized[: self._max_fallback_tools], "complex_keep_prioritized_allowed"
