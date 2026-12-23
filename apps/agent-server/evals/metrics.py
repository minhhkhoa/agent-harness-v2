#//- các hàm tính chỉ số eval (tool precision/recall/f1) và llm-as-a-judge
import json
import re

from app.core.context import ExecutionContext
from app.llm.contract import LLMGateway
from evals.schemas import JudgeVerdict

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def compute_tool_precision_recall_f1(
    expected_tools: list[str],
    actual_tools: list[str],
) -> tuple[float, float, float]:
    #//- tính precision, recall và f1 giữa tập tool kỳ vọng và tập tool thực tế
    exp = {name.strip() for name in expected_tools if name and name.strip()}
    act = {name.strip() for name in actual_tools if name and name.strip()}

    if not exp and not act:
        return 1.0, 1.0, 1.0
    if not exp and act:
        return 0.0, 1.0, 0.0
    if exp and not act:
        return 1.0, 0.0, 0.0

    tp = len(exp & act)
    precision = tp / len(act)
    recall = tp / len(exp)
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return round(precision, 4), round(recall, 4), round(f1, 4)


def _parse_judge_payload(raw_text: str, pass_threshold: float) -> JudgeVerdict:
    #//- trích xuất json {"score": float, "reason": str} an toàn kể cả khi llm bọc code fence
    cleaned = (raw_text or "").strip()
    match = _JSON_OBJECT_RE.search(cleaned)
    if not match:
        return JudgeVerdict(score=0.0, passed=False, reason=f"invalid judge output: {cleaned[:160]}")
    try:
        data = json.loads(match.group(0))
        raw_score = float(data.get("score", 0.0))
        score = max(0.0, min(1.0, raw_score))
        reason = str(data.get("reason", "")).strip()
        return JudgeVerdict(score=round(score, 4), passed=score >= pass_threshold, reason=reason)
    except Exception as exc:
        return JudgeVerdict(score=0.0, passed=False, reason=f"failed to parse judge json: {exc}")


class LLMAsJudge:
    #//- dùng LLMGateway chấm mức độ tương đồng về ý nghĩa và độ chính xác so với expected_answer
    def __init__(self, llm_gateway: LLMGateway, pass_threshold: float = 0.7) -> None:
        self._llm = llm_gateway
        self._pass_threshold = max(0.0, min(1.0, pass_threshold))

    async def evaluate(
        self,
        *,
        query: str,
        expected_answer: str,
        actual_answer: str,
        ctx: ExecutionContext,
    ) -> JudgeVerdict:
        #//- gọi llm chấm điểm theo thang 0.0 -> 1.0 và trả về verdict json
        messages = [
            {
                "role": "system",
                "content": (
                    "You are a strict evaluation judge. Compare the actual answer against the expected answer "
                    "for correctness and completeness. Respond ONLY with a JSON object: "
                    '{"score": <float 0.0 to 1.0>, "reason": "<short explanation>"}.'
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Query: {query}\n"
                    f"Expected answer: {expected_answer}\n"
                    f"Actual answer: {actual_answer}"
                ),
            },
        ]
        res = await self._llm.invoke(messages, tools=None, context=ctx, feature="eval:judge")
        return _parse_judge_payload(res.content, self._pass_threshold)
