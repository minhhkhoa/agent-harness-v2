#//- intent router 3 tầng đa ngôn ngữ không tốn llm (dialogue state + regex + vocab/bm25)
import re
import time
from dataclasses import dataclass

from app.core.context import ExecutionContext
from app.core.enums import AccessLevel, BuiltinToolName, IntentType, RoutingLayer, ToolAccessLevel
from app.core.schemas import RolePolicy
from app.routing.bm25 import BM25ToolIndex
from app.routing.schemas import DialogueContext, LocaleRules, RoutingDecision, ToolScore
from app.routing.text_utils import (
    detect_generic_entity,
    get_default_locale_rules,
    normalize_text,
    split_clauses_with_negation,
    strip_non_math_entities,
    tokenize,
)
from app.tools.contract import ToolContract


@dataclass(frozen=True)
class _CompiledRuleSet:
    #//- bộ regex đã biên dịch sẵn cho 1 cấu hình LocaleRules để tránh compile lại mỗi request
    chitchat: tuple[re.Pattern[str], ...]
    math: tuple[re.Pattern[str], ...]
    date: tuple[re.Pattern[str], ...]
    image: tuple[re.Pattern[str], ...]
    knowledge: tuple[re.Pattern[str], ...]
    action: tuple[re.Pattern[str], ...]
    inquiry: tuple[re.Pattern[str], ...]
    confirmation: tuple[re.Pattern[str], ...]

#//- pattern nhận diện trợ lý đang đặt câu hỏi xác nhận ở lượt trước (vi + en)
_PENDING_CONFIRM_ASSISTANT_RE = re.compile(
    r"(?:xac\s+nhan|dong\s+y|chac\s+chan|co\s+muon\s+tiep\s+tuc|thuc\s+hien\s+khong|confirm|proceed|are\s+you\s+sure|would\s+you\s+like\s+to\s+proceed|shall\s+i)",
    re.IGNORECASE,
)


def resolve_tool_routing_role(
    ctx: ExecutionContext,
    role_policy: RolePolicy | None = None,
) -> AccessLevel:
    #//- quy đổi role tùy ý của dịch vụ ngoài về đúng 3 bậc chung PUBLIC/INTERNAL/ADMIN của harness
    role_code = (ctx.role_code or "").strip().lower()
    admin_roles = {r.strip().lower() for r in (role_policy.admin_roles if role_policy else []) if r and r.strip()}
    internal_roles = {r.strip().lower() for r in (role_policy.internal_roles if role_policy else []) if r and r.strip()}

    if role_code and role_code in admin_roles:
        return AccessLevel.ADMIN
    if role_code and role_code in internal_roles:
        return AccessLevel.INTERNAL
    if role_policy is not None and role_code and role_policy.role_tool_access:
        for policy_role, levels in role_policy.role_tool_access.items():
            if policy_role.strip().lower() == role_code:
                if ToolAccessLevel.DESTRUCTIVE in levels:
                    return AccessLevel.ADMIN
                if ToolAccessLevel.WRITE in levels:
                    return AccessLevel.INTERNAL
                return AccessLevel.PUBLIC
    #//- chỉ fallback is_staff khi dự án chưa cấu hình internal_roles (đồng nhất với rbac tầng tool)
    if ctx.is_staff and not internal_roles:
        return AccessLevel.INTERNAL
    return AccessLevel.PUBLIC


def _compile_patterns(patterns: list[str]) -> tuple[re.Pattern[str], ...]:
    #//- biên dịch danh sách regex từ LocaleRules thành tuple bất biến
    return tuple(re.compile(pat, re.IGNORECASE) for pat in patterns if pat and pat.strip())


def _compile_rule_set(rules: LocaleRules) -> _CompiledRuleSet:
    #//- biên dịch toàn bộ các nhóm pattern của 1 LocaleRules
    return _CompiledRuleSet(
        chitchat=_compile_patterns(rules.chitchat_patterns),
        math=_compile_patterns(rules.math_patterns),
        date=_compile_patterns(rules.date_patterns),
        image=_compile_patterns(rules.image_patterns),
        knowledge=_compile_patterns(rules.knowledge_patterns),
        action=_compile_patterns(rules.action_patterns),
        inquiry=_compile_patterns(rules.inquiry_patterns),
        confirmation=_compile_patterns(rules.confirmation_patterns),
    )


def _matches_any(text: str, patterns: tuple[re.Pattern[str], ...] | list[re.Pattern[str]]) -> bool:
    #//- kiểm tra text có khớp bất kỳ pattern nào không
    return any(pat.search(text) for pat in patterns)


def _has_pending_confirmation(
    dialogue: DialogueContext | None,
    rules: LocaleRules,
) -> bool:
    #//- xác định phiên hội thoại có đang chờ người dùng xác nhận thao tác từ lượt trước hay không
    if dialogue is None:
        return False
    if dialogue.has_pending_confirmation:
        return True
    if not dialogue.last_assistant_message:
        return False
    normalized_last = normalize_text(dialogue.last_assistant_message, do_strip_accents=rules.strip_accents)
    return bool(_PENDING_CONFIRM_ASSISTANT_RE.search(normalized_last))


def _check_dialogue_state_continuation(
    query: str,
    dialogue: DialogueContext | None,
    rules: LocaleRules,
) -> IntentType | None:
    #//- nếu người dùng trả lời xác nhận ngắn khi đang chờ confirm thì nối tiếp intent trước (tránh rơi vào CHITCHAT)
    if dialogue is None or not _has_pending_confirmation(dialogue, rules):
        return None
    normalized = normalize_text(query, do_strip_accents=rules.strip_accents)
    confirm_patterns = _compile_patterns(rules.confirmation_patterns)
    if _matches_any(normalized, confirm_patterns):
        return dialogue.last_intent or IntentType.ACTION
    return None


#//- mẫu câu mệnh lệnh hành động mở đầu để không bị từ "thông tin"/"info" kéo nhầm sang KNOWLEDGE
_IMPERATIVE_ACTION_RE = re.compile(
    r"^(?:hay|vui\s+long|giup\s+toi|lam\s+on|please|kindly|xem|tra\s+cuu|kiem\s+tra|tim|tim\s+kiem|lay|mo|gui|tao|cap\s+nhat|show|view|get|check|find|search|lookup|fetch|open|send|create|update)\s+",
    re.IGNORECASE,
)
#//- mẫu câu hỏi thực sự rõ ràng (luôn ưu tiên inquiry ngay cả khi bắt đầu bằng động từ)
_STRICT_QUESTION_RE = re.compile(
    r"\b(?:la\s+gi|nhu\s+the\s+nao|the\s+nao|ra\s+sao|bao\s+nhieu|bao\s+lau|o\s+dau|khi\s+nao|tai\s+sao|vi\s+sao|co\s+duoc\s+khong|co\s+mat\s+phi\s+khong|co\s+the\s+khong|chinh\s+sach|quy\s+dinh|quy\s+trinh|what|how|why|where|when|who|which|policy|policies|can\s+i|is\s+it|does\s+it)\b",
    re.IGNORECASE,
)


def _check_inquiry_dominance(
    text: str,
    rules: LocaleRules,
) -> bool:
    #//- phân biệt câu hỏi thông tin/chính sách với câu yêu cầu thực thi hành động
    normalized = normalize_text(text, do_strip_accents=rules.strip_accents)
    inquiry_patterns = _compile_patterns(rules.inquiry_patterns)
    if not _matches_any(normalized, inquiry_patterns):
        return False
    #//- câu mệnh lệnh không có dấu hỏi và không chứa từ nghi vấn/chính sách rõ ràng thì ưu tiên ACTION
    if (
        _IMPERATIVE_ACTION_RE.search(normalized)
        and not normalized.endswith("?")
        and not _STRICT_QUESTION_RE.search(normalized)
    ):
        return False
    return True


def _exclude_negated_tools(
    tool_scores: list[ToolScore],
    tools_by_name: dict[str, ToolContract],
    negated_clauses: list[str],
    active_clauses: list[str],
    entities: list[str],
    *,
    do_strip_accents: bool,
) -> list[ToolScore]:
    #//- loại các tool có động từ/tên riêng chỉ xuất hiện trong mệnh đề phủ định (tránh lọt cancel_order ở T35/T36)
    if not negated_clauses or not tool_scores:
        return tool_scores
    entity_tokens: set[str] = set()
    for ent in entities:
        if ent.startswith("id:"):
            entity_tokens.update(tokenize(ent[3:], do_strip_accents=do_strip_accents))
    neg_tokens: set[str] = set()
    for clause in negated_clauses:
        neg_tokens.update(tokenize(clause, do_strip_accents=do_strip_accents))
    act_tokens: set[str] = set()
    for clause in active_clauses:
        act_tokens.update(tokenize(clause, do_strip_accents=do_strip_accents))
    negated_only = neg_tokens - act_tokens - entity_tokens
    if not negated_only:
        return tool_scores

    kept: list[ToolScore] = []
    for item in tool_scores:
        contract = tools_by_name.get(item.tool_name)
        if contract is None:
            kept.append(item)
            continue
        #//- chỉ xét token của tên tool và 2 từ đầu mô tả (thường là động từ hành động đặc trưng)
        name_tokens = set(tokenize(contract.name, do_strip_accents=do_strip_accents))
        desc_head_tokens = set(tokenize(contract.description or "", do_strip_accents=do_strip_accents)[:2])
        if (name_tokens | desc_head_tokens) & negated_only:
            continue
        kept.append(item)
    return kept


def _merge_url_tool_scores(
    tools: list[ToolContract],
    existing: list[ToolScore],
    entities: list[str],
) -> list[ToolScore]:
    #//- khi có url trong câu hỏi thì ưu tiên kéo thêm built-in fetch_web_page/search_web nếu đang khả dụng
    if not any(ent.startswith("url:") for ent in entities):
        return existing
    existing_names = {item.tool_name for item in existing}
    merged = list(existing)
    for tool in tools:
        if tool.is_active and tool.name == BuiltinToolName.FETCH_WEB_PAGE and tool.name not in existing_names:
            merged.append(
                ToolScore(
                    tool_name=tool.name,
                    tool_id=tool.resolved_id,
                    score=1.5,
                    matched_terms=["url"],
                )
            )
    merged.sort(key=lambda item: item.score, reverse=True)
    return merged


class IntentRouter:
    #//- bộ định tuyến intent 3 tầng không tốn llm (latency mục tiêu < 15ms/câu)
    def __init__(self, default_rules: LocaleRules | None = None) -> None:
        self._default_rules = default_rules or get_default_locale_rules()
        self._rules_cache: dict[str, _CompiledRuleSet] = {}
        #//- biên dịch sẵn bộ regex mặc định lúc khởi tạo để tránh cold-start latency ở lượt route đầu tiên
        self._default_rules_key = self._default_rules.model_dump_json()
        self._rules_cache[self._default_rules_key] = _compile_rule_set(self._default_rules)

    def _get_compiled(self, rules: LocaleRules) -> _CompiledRuleSet:
        #//- tái dùng bộ regex đã compile theo nội dung json của LocaleRules
        if rules is self._default_rules:
            return self._rules_cache[self._default_rules_key]
        cache_key = rules.model_dump_json()
        compiled = self._rules_cache.get(cache_key)
        if compiled is None:
            compiled = _compile_rule_set(rules)
            self._rules_cache[cache_key] = compiled
        return compiled

    def route(
        self,
        query: str,
        *,
        ctx: ExecutionContext,
        tools: list[ToolContract] | None = None,
        role_policy: RolePolicy | None = None,
        dialogue: DialogueContext | None = None,
        locale_rules: LocaleRules | None = None,
        top_k: int = 5,
    ) -> RoutingDecision:
        #//- phân loại 1 câu hỏi qua 3 tầng: dialogue state -> regex -> vocab/bm25 (báo confidence trung thực)
        start = time.perf_counter()
        rules = locale_rules or self._default_rules
        active_tools = [t for t in (tools or []) if t.is_active]
        routing_role = resolve_tool_routing_role(ctx, role_policy)
        raw_query = (query or "").strip()

        def _done(
            intent: IntentType,
            confidence: float,
            matched_layer: str,
            reason: str,
            *,
            active_clauses: list[str] | None = None,
            entities: list[str] | None = None,
            tool_scores: list[ToolScore] | None = None,
        ) -> RoutingDecision:
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 3)
            return RoutingDecision(
                intent=intent,
                confidence=confidence,
                routing_role=routing_role,
                matched_layer=matched_layer,  # type: ignore[arg-type]
                active_clauses=active_clauses or [],
                detected_entities=entities or [],
                tool_scores=tool_scores or [],
                latency_ms=elapsed_ms,
                reason=reason,
            )

        #//- tầng 1: nối mạch hội thoại khi đang chờ xác nhận (ngăn câu "ok"/"có" rơi vào CHITCHAT)
        continued_intent = _check_dialogue_state_continuation(raw_query, dialogue, rules)
        if continued_intent is not None:
            return _done(
                continued_intent,
                0.92,
                RoutingLayer.DIALOGUE_STATE,
                "continued_pending_confirmation",
                active_clauses=[raw_query] if raw_query else [],
            )

        if not raw_query:
            if dialogue and dialogue.has_image:
                return _done(IntentType.IMAGE_ANALYSIS, 0.95, RoutingLayer.REGEX, "image_attached_empty_query")
            return _done(IntentType.CHITCHAT, 0.5, RoutingLayer.FALLBACK, "empty_query")

        #//- chuẩn hóa, tách mệnh đề phủ định và nhận diện entity kỹ thuật chung
        compiled = self._get_compiled(rules)
        entities = detect_generic_entity(raw_query)
        active_clauses, negated_clauses = split_clauses_with_negation(raw_query, rules)
        effective_text = " ".join(active_clauses) if active_clauses else raw_query
        normalized_raw = normalize_text(raw_query, do_strip_accents=rules.strip_accents)
        normalized_eff = normalize_text(effective_text, do_strip_accents=rules.strip_accents)
        #//- loại ngày/giờ/url/email/mã id trước khi kiểm tra math_patterns để tránh 25/12 bị nhầm thành phép chia
        normalized_math = normalize_text(strip_non_math_entities(effective_text), do_strip_accents=rules.strip_accents)

        #//- nếu toàn bộ câu chỉ là mệnh đề phủ định -> không tự đoán action, đẩy về KNOWLEDGE/fallback an toàn
        if not active_clauses:
            return _done(
                IntentType.KNOWLEDGE,
                0.45,
                RoutingLayer.REGEX,
                "all_clauses_negated",
                active_clauses=[],
                entities=entities,
            )

        #//- tầng 2: regex cho các mẫu chắc chắn (khớp cả câu hoặc mọi mệnh đề đều là chitchat)
        is_chitchat = _matches_any(normalized_raw, compiled.chitchat) or all(
            _matches_any(normalize_text(cl, do_strip_accents=rules.strip_accents), compiled.chitchat)
            for cl in active_clauses
        )
        if is_chitchat and not (dialogue and dialogue.has_image) and not entities and not negated_clauses:
            return _done(
                IntentType.CHITCHAT,
                0.95,
                RoutingLayer.REGEX,
                "matched_chitchat_pattern",
                active_clauses=active_clauses,
                entities=entities,
            )

        has_image = bool(dialogue and dialogue.has_image) or _matches_any(normalized_eff, compiled.image)
        is_math = _matches_any(normalized_math, compiled.math)
        has_date_entity = any(ent.startswith("date:") for ent in entities)
        is_date = _matches_any(normalized_eff, compiled.date) or has_date_entity
        has_action = _matches_any(normalized_eff, compiled.action)
        is_knowledge = _matches_any(normalized_eff, compiled.knowledge)
        is_inquiry = _check_inquiry_dominance(effective_text, rules)

        #//- tầng 3: vocab động + bm25 trên danh sách tool của đúng (project_code, tenant_id)
        tools_by_name = {tool.name: tool for tool in active_tools}
        index = BM25ToolIndex(active_tools, do_strip_accents=rules.strip_accents)
        raw_tool_scores = index.score(effective_text, top_k=top_k) if active_tools else []
        tool_scores = _exclude_negated_tools(
            raw_tool_scores,
            tools_by_name,
            negated_clauses,
            active_clauses,
            entities,
            do_strip_accents=rules.strip_accents,
        )
        non_url_tool_scores = [item for item in tool_scores if item.tool_name != BuiltinToolName.FETCH_WEB_PAGE]
        tool_scores = _merge_url_tool_scores(active_tools, tool_scores, entities)
        has_url = any(ent.startswith("url:") for ent in entities)
        #//- tránh nâng lên COMPLEX hoặc đè DATE khi chỉ khớp duy nhất 1 từ chung (vd: "ngay" lặp nhiều lần trong description)
        has_strong_tool_match = bool(
            tool_scores
            and len(tool_scores[0].matched_terms) >= 2
            and tool_scores[0].score >= 0.8
        )
        #//- chỉ coi là ghép ảnh + hành động khi có tool ghi/xóa khớp trong bm25 (tránh đẩy câu đọc ảnh thuần sang COMPLEX)
        has_mutating_tool_match = any(
            (contract := tools_by_name.get(item.tool_name)) is not None
            and contract.access_level in (ToolAccessLevel.WRITE, ToolAccessLevel.DESTRUCTIVE)
            for item in tool_scores
        )

        #//- kiểm tra đa ý định (COMPLEX) khi có từ 2 nhóm tín hiệu mạnh chồng lấn (ngày tháng đi kèm action chỉ là tham số)
        signal_count = sum(
            [
                has_image and (is_math or is_knowledge or has_mutating_tool_match),
                is_math and (has_action or has_strong_tool_match),
                has_url and has_strong_tool_match and len(non_url_tool_scores) >= 2,
            ]
        )
        if signal_count >= 1:
            return _done(
                IntentType.COMPLEX,
                0.85,
                RoutingLayer.REGEX if not has_strong_tool_match else RoutingLayer.BM25,
                "multiple_overlapping_signals",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        if has_image:
            return _done(
                IntentType.IMAGE_ANALYSIS,
                0.92,
                RoutingLayer.REGEX,
                "matched_image_signal",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        if is_math:
            return _done(
                IntentType.MATH,
                0.9,
                RoutingLayer.REGEX,
                "matched_math_pattern",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        #//- chỉ trả DATE khi không có hành động/tool nghiệp vụ đi kèm (ngày mai/25/12 trong câu action là tham số)
        if is_date and not (has_action and tool_scores) and not has_strong_tool_match:
            return _done(
                IntentType.DATE,
                0.88,
                RoutingLayer.REGEX,
                "matched_date_pattern",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        #//- câu chứa url mà không khớp mạnh nhiều tool nội bộ -> ưu tiên KNOWLEDGE để kéo fetch_web_page
        if has_url and not non_url_tool_scores:
            return _done(
                IntentType.KNOWLEDGE,
                0.78,
                RoutingLayer.REGEX,
                "url_detected_fetch_web",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        #//- nếu là câu hỏi thông tin/chính sách chiếm ưu thế thì ưu tiên KNOWLEDGE kể cả khi có từ khóa gần tool
        if is_knowledge or (is_inquiry and not has_strong_tool_match):
            return _done(
                IntentType.KNOWLEDGE,
                0.8 if is_knowledge else 0.72,
                RoutingLayer.REGEX,
                "matched_knowledge_or_inquiry",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        if tool_scores:
            if is_inquiry:
                return _done(
                    IntentType.KNOWLEDGE,
                    0.75,
                    RoutingLayer.BM25,
                    "inquiry_dominance_over_tool_match",
                    active_clauses=active_clauses,
                    entities=entities,
                    tool_scores=tool_scores,
                )
            return _done(
                IntentType.ACTION,
                min(0.95, 0.55 + tool_scores[0].score * 0.15),
                RoutingLayer.BM25,
                "matched_tool_bm25",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        #//- tái dùng index.vocab thay vì gọi lại extract_tool_vocab (chỉ khớp khi có giao token thật)
        vocab = index.vocab
        query_tokens = set(tokenize(effective_text, do_strip_accents=rules.strip_accents))
        if has_action and vocab and (query_tokens & vocab):
            return _done(
                IntentType.ACTION,
                0.55,
                RoutingLayer.VOCAB,
                "matched_action_verb_with_project_vocab",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        if has_url:
            return _done(
                IntentType.KNOWLEDGE,
                0.65,
                RoutingLayer.REGEX,
                "url_detected_without_tool_match",
                active_clauses=active_clauses,
                entities=entities,
                tool_scores=tool_scores,
            )

        #//- không khớp tín hiệu rõ ràng -> báo trung thực confidence thấp + fallback để 5.3 xử lý an toàn
        return _done(
            IntentType.COMPLEX,
            0.25,
            RoutingLayer.FALLBACK,
            "no_clear_signal_fallback",
            active_clauses=active_clauses,
            entities=entities,
            tool_scores=[],
        )
