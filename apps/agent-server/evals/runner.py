#//- bộ chạy eval suite v1: nạp dataset jsonl/json, chấm routing/tools/hop/answer và định dạng bảng điểm
import json
from pathlib import Path

from app.core.context import ExecutionContext
from app.routing.tool_filter import DynamicToolFilter
from app.tools.builtin.executor import get_builtin_tool_contracts
from app.tools.contract import ToolContract
from evals.metrics import compute_tool_precision_recall_f1
from evals.schemas import (
    AnswerJudge,
    EvalCase,
    EvalCaseResult,
    EvalReport,
    EvalSummary,
    EvalThresholds,
)


def load_eval_cases(dataset_path: str | Path) -> list[EvalCase]:
    #//- đọc danh sách test case từ file .jsonl hoặc .json (giữ nguyên utf-8)
    path = Path(dataset_path)
    if not path.exists():
        raise FileNotFoundError(f"eval dataset not found: {path}")

    raw_text = path.read_text(encoding="utf-8").strip()
    if not raw_text:
        return []

    if path.suffix.lower() == ".json":
        parsed = json.loads(raw_text)
        if not isinstance(parsed, list):
            raise ValueError("json eval dataset must be a list of case objects")
        return [EvalCase.model_validate(item) for item in parsed]

    cases: list[EvalCase] = []
    for line_no, line in enumerate(raw_text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid jsonl at line {line_no}: {exc}") from exc
        cases.append(EvalCase.model_validate(obj))
    return cases


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 4)


async def run_eval_suite(
    cases: list[EvalCase],
    *,
    tool_filter: DynamicToolFilter | None = None,
    tools: list[ToolContract] | None = None,
    judge: AnswerJudge | None = None,
    thresholds: EvalThresholds | None = None,
) -> EvalReport:
    #//- chạy đánh giá toàn bộ danh sách EvalCase và tổng hợp trạng thái PASS/FAIL theo ngưỡng
    active_filter = tool_filter or DynamicToolFilter()
    active_tools = list(tools) if tools is not None else get_builtin_tool_contracts()
    active_thresholds = thresholds or EvalThresholds()

    #//- warm-up 1 lượt nhẹ trước khi đo để tránh nhiễu cold-start ở dataset nhỏ
    if cases:
        first_case = cases[0]
        warmup_ctx = ExecutionContext(
            project_code=first_case.project_code,
            tenant_id=first_case.tenant_id,
            session_id="eval:warmup",
            channel="eval",
        )
        active_filter.filter(first_case.query, ctx=warmup_ctx, tools=active_tools)

    results: list[EvalCaseResult] = []
    routing_hits: list[float] = []
    latencies: list[float] = []
    precisions: list[float] = []
    recalls: list[float] = []
    f1s: list[float] = []
    hops: list[float] = []
    answer_scores: list[float] = []

    for case in cases:
        ctx = ExecutionContext(
            project_code=case.project_code,
            tenant_id=case.tenant_id,
            session_id=f"eval:{case.id}",
            channel="eval",
        )
        decision, filter_res = active_filter.filter(case.query, ctx=ctx, tools=active_tools)
        actual_intent = case.actual_intent or decision.intent
        actual_tools = list(case.actual_tools) if case.actual_tools is not None else list(filter_res.selected_tools)
        hop_count = case.hop_count if case.hop_count is not None else len(case.actual_tools or [])

        latencies.append(decision.latency_ms)
        hops.append(float(hop_count))

        case_passed = True
        routing_ok: bool | None = None
        if case.expected_intent:
            routing_ok = actual_intent.strip().upper() == case.expected_intent.strip().upper()
            routing_hits.append(1.0 if routing_ok else 0.0)
            if not routing_ok:
                case_passed = False

        tool_p: float | None = None
        tool_r: float | None = None
        tool_f1: float | None = None
        if case.expected_tools:
            tool_p, tool_r, tool_f1 = compute_tool_precision_recall_f1(case.expected_tools, actual_tools)
            precisions.append(tool_p)
            recalls.append(tool_r)
            f1s.append(tool_f1)
            if active_thresholds.min_tool_f1 > 0 and tool_f1 < active_thresholds.min_tool_f1:
                case_passed = False

        answer_score: float | None = None
        answer_reason = ""
        if judge is not None and case.expected_answer and case.actual_answer:
            verdict = await judge.evaluate(
                query=case.query,
                expected_answer=case.expected_answer,
                actual_answer=case.actual_answer,
                ctx=ctx,
            )
            answer_score = verdict.score
            answer_reason = verdict.reason
            answer_scores.append(verdict.score)
            if verdict.score < active_thresholds.min_answer_score:
                case_passed = False

        results.append(
            EvalCaseResult(
                id=case.id,
                query=case.query,
                expected_intent=case.expected_intent,
                actual_intent=actual_intent,
                routing_ok=routing_ok,
                routing_latency_ms=round(decision.latency_ms, 3),
                expected_tools=list(case.expected_tools),
                actual_tools=actual_tools,
                tool_precision=tool_p,
                tool_recall=tool_r,
                tool_f1=tool_f1,
                hop_count=hop_count,
                answer_score=answer_score,
                answer_reason=answer_reason,
                passed=case_passed,
            )
        )

    passed_count = sum(1 for item in results if item.passed)
    summary = EvalSummary(
        total_cases=len(results),
        passed_cases=passed_count,
        failed_cases=len(results) - passed_count,
        routing_checked=len(routing_hits),
        routing_accuracy=_mean(routing_hits),
        avg_routing_latency_ms=round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
        tool_checked=len(f1s),
        avg_tool_precision=_mean(precisions),
        avg_tool_recall=_mean(recalls),
        avg_tool_f1=_mean(f1s),
        avg_hop_count=round(sum(hops) / len(hops), 2) if hops else 0.0,
        answer_checked=len(answer_scores),
        avg_answer_score=_mean(answer_scores),
    )

    failure_reasons: list[str] = []
    if (
        summary.routing_accuracy is not None
        and summary.routing_accuracy < active_thresholds.min_routing_accuracy
    ):
        failure_reasons.append(
            f"routing_accuracy {summary.routing_accuracy:.2%} < {active_thresholds.min_routing_accuracy:.2%}"
        )
    if (
        summary.avg_tool_f1 is not None
        and active_thresholds.min_tool_f1 > 0
        and summary.avg_tool_f1 < active_thresholds.min_tool_f1
    ):
        failure_reasons.append(
            f"avg_tool_f1 {summary.avg_tool_f1:.4f} < {active_thresholds.min_tool_f1:.4f}"
        )
    if (
        summary.avg_answer_score is not None
        and summary.avg_answer_score < active_thresholds.min_answer_score
    ):
        failure_reasons.append(
            f"avg_answer_score {summary.avg_answer_score:.4f} < {active_thresholds.min_answer_score:.4f}"
        )
    if (
        results
        and active_thresholds.max_avg_routing_latency_ms > 0
        and summary.avg_routing_latency_ms > active_thresholds.max_avg_routing_latency_ms
    ):
        failure_reasons.append(
            f"avg_routing_latency_ms {summary.avg_routing_latency_ms:.3f} > "
            f"{active_thresholds.max_avg_routing_latency_ms:.3f}"
        )

    return EvalReport(
        thresholds=active_thresholds,
        summary=summary,
        overall_passed=len(failure_reasons) == 0,
        failure_reasons=failure_reasons,
        results=results,
    )


def format_eval_report(report: EvalReport) -> str:
    #//- xuất bảng điểm gọn dễ đọc trên terminal/ci log
    lines: list[str] = []
    lines.append(
        f"{'ID':<12} {'STATUS':<6} {'INTENT (EXP->ACT)':<26} {'LAT(ms)':>8} {'TOOL_F1':>8} {'ANS':>6}"
    )
    lines.append("-" * 74)
    for item in report.results:
        status = "PASS" if item.passed else "FAIL"
        exp_i = item.expected_intent or "-"
        act_i = item.actual_intent or "-"
        intent_col = f"{exp_i}->{act_i}"
        f1_col = f"{item.tool_f1:.2f}" if item.tool_f1 is not None else "-"
        ans_col = f"{item.answer_score:.2f}" if item.answer_score is not None else "-"
        lines.append(
            f"{item.id:<12} {status:<6} {intent_col:<26} {item.routing_latency_ms:>8.3f} {f1_col:>8} {ans_col:>6}"
        )

    s = report.summary
    lines.append("-" * 74)
    overall = "PASS" if report.overall_passed else "FAIL"
    r_acc = f"{s.routing_accuracy:.2%}" if s.routing_accuracy is not None else "-"
    t_p = f"{s.avg_tool_precision:.2f}" if s.avg_tool_precision is not None else "-"
    t_r = f"{s.avg_tool_recall:.2f}" if s.avg_tool_recall is not None else "-"
    t_f1 = f"{s.avg_tool_f1:.2f}" if s.avg_tool_f1 is not None else "-"
    a_sc = f"{s.avg_answer_score:.2f}" if s.avg_answer_score is not None else "-"
    lines.append(
        f"SUMMARY [{overall}] cases={s.passed_cases}/{s.total_cases} | "
        f"routing_acc={r_acc} | avg_lat={s.avg_routing_latency_ms:.3f}ms | "
        f"tool_P/R/F1={t_p}/{t_r}/{t_f1} | avg_hops={s.avg_hop_count:.2f} | answer={a_sc}"
    )
    for reason in report.failure_reasons:
        lines.append(f"  - FAIL REASON: {reason}")
    return "\n".join(lines)
