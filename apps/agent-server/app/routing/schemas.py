#//- định nghĩa các pydantic contract chuẩn cho intent router 3 tầng và dynamic tool filter (slice 5)
from typing import Literal

from pydantic import BaseModel, Field

from app.core.schemas import AccessLevel

IntentType = Literal[
    "CHITCHAT",
    "MATH",
    "DATE",
    "KNOWLEDGE",
    "ACTION",
    "IMAGE_ANALYSIS",
    "COMPLEX",
]

RoutingLayer = Literal[
    "regex",
    "dialogue_state",
    "vocab",
    "bm25",
    "fallback",
]


class LocaleRules(BaseModel):
    #//- quy tắc chuẩn hóa và nhận diện cấu trúc ngôn ngữ động (không khóa cứng riêng tiếng việt)
    locale: str = Field(default="default", min_length=1)
    strip_accents: bool = False
    negation_patterns: list[str] = Field(default_factory=list)
    inquiry_patterns: list[str] = Field(default_factory=list)
    confirmation_patterns: list[str] = Field(default_factory=list)
    chitchat_patterns: list[str] = Field(default_factory=list)
    math_patterns: list[str] = Field(default_factory=list)
    date_patterns: list[str] = Field(default_factory=list)
    image_patterns: list[str] = Field(default_factory=list)
    knowledge_patterns: list[str] = Field(default_factory=list)
    action_patterns: list[str] = Field(default_factory=list)


class DialogueContext(BaseModel):
    #//- ngữ cảnh hội thoại tối giản hỗ trợ nối mạch, chờ xác nhận và ưu tiên ảnh
    last_assistant_message: str | None = None
    last_intent: IntentType | None = None
    has_pending_confirmation: bool = False
    has_image: bool = False
    recent_tool_names: list[str] = Field(default_factory=list)


class ToolScore(BaseModel):
    #//- điểm khớp giữa câu truy vấn và 1 tool từ tầng vocab/bm25
    tool_name: str = Field(..., min_length=1)
    tool_id: str = Field(..., min_length=1)
    score: float = Field(default=0.0, ge=0.0)
    matched_terms: list[str] = Field(default_factory=list)


class RoutingDecision(BaseModel):
    #//- kết quả phân loại intent đầu ra của router 3 tầng (không tốn llm)
    intent: IntentType
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    routing_role: AccessLevel = "PUBLIC"
    matched_layer: RoutingLayer = "fallback"
    active_clauses: list[str] = Field(default_factory=list)
    detected_entities: list[str] = Field(default_factory=list)
    tool_scores: list[ToolScore] = Field(default_factory=list)
    latency_ms: float = Field(default=0.0, ge=0.0)
    reason: str = ""


class ToolFilterResult(BaseModel):
    #//- kết quả cuối cùng sau khi kết hợp rbac tầng tool và dynamic tool filter theo intent
    selected_tools: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    denied_tools: dict[str, str] = Field(default_factory=dict)
    reason: str = ""
