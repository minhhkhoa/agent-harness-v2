#//- định nghĩa schema dữ liệu và protocol cho eval suite v1 (evals/)
from typing import Protocol

from pydantic import BaseModel, Field

from app.core.context import ExecutionContext


class EvalCase(BaseModel):
    #//- 1 test case chuẩn jsonl (tương thích trực tiếp với GoldenCaseDTO từ feedback export)
    id: str = Field(..., min_length=1)
    project_code: str = Field(default="demo", min_length=1)
    tenant_id: str = Field(default="default")
    query: str = Field(..., min_length=1)
    expected_intent: str | None = None
    expected_tools: list[str] = Field(default_factory=list)
    expected_agent: str | None = None
    expected_answer: str | None = None
    #//- các trường kết quả thực tế tùy chọn khi đánh giá lại output đã thu thập hoặc chạy offline
    actual_intent: str | None = None
    actual_tools: list[str] | None = None
    actual_agent: str | None = None
    actual_answer: str | None = None
    hop_count: int | None = None
    tags: list[str] = Field(default_factory=list)


class JudgeVerdict(BaseModel):
    #//- kết quả chấm điểm câu trả lời từ llm-as-a-judge
    score: float = Field(..., ge=0.0, le=1.0)
    passed: bool
    reason: str = ""


class EvalThresholds(BaseModel):
    #//- ngưỡng đạt/trượt để biến eval suite thành chốt chặn regression trong ci
    min_routing_accuracy: float = Field(default=0.8, ge=0.0, le=1.0)
    min_tool_f1: float = Field(default=0.0, ge=0.0, le=1.0)
    min_answer_score: float = Field(default=0.7, ge=0.0, le=1.0)
    max_avg_routing_latency_ms: float = Field(default=15.0, ge=0.0)


class EvalCaseResult(BaseModel):
    #//- kết quả đánh giá chi tiết của 1 test case
    id: str
    query: str
    expected_intent: str | None = None
    actual_intent: str | None = None
    routing_ok: bool | None = None
    routing_latency_ms: float = 0.0
    expected_tools: list[str] = Field(default_factory=list)
    actual_tools: list[str] = Field(default_factory=list)
    tool_precision: float | None = None
    tool_recall: float | None = None
    tool_f1: float | None = None
    hop_count: int = 0
    answer_score: float | None = None
    answer_reason: str = ""
    passed: bool = True


class EvalSummary(BaseModel):
    #//- chỉ số tổng hợp trên toàn bộ dataset
    total_cases: int = 0
    passed_cases: int = 0
    failed_cases: int = 0
    routing_checked: int = 0
    routing_accuracy: float | None = None
    avg_routing_latency_ms: float = 0.0
    tool_checked: int = 0
    avg_tool_precision: float | None = None
    avg_tool_recall: float | None = None
    avg_tool_f1: float | None = None
    avg_hop_count: float = 0.0
    answer_checked: int = 0
    avg_answer_score: float | None = None


class EvalReport(BaseModel):
    #//- báo cáo hoàn chỉnh sau 1 lần chạy eval suite
    thresholds: EvalThresholds
    summary: EvalSummary
    overall_passed: bool
    failure_reasons: list[str] = Field(default_factory=list)
    results: list[EvalCaseResult] = Field(default_factory=list)


class AnswerJudge(Protocol):
    #//- giao diện chấm điểm độ đúng của câu trả lời cuối (llm-as-a-judge hoặc mock)
    async def evaluate(
        self,
        *,
        query: str,
        expected_answer: str,
        actual_answer: str,
        ctx: ExecutionContext,
    ) -> JudgeVerdict: ...
