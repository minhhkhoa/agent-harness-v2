#//- cli chạy eval suite v1: python -m evals.run --dataset <file.jsonl>
import argparse
import asyncio
import sys
from pathlib import Path

from evals.metrics import LLMAsJudge
from evals.runner import format_eval_report, load_eval_cases, run_eval_suite
from evals.schemas import AnswerJudge, EvalThresholds


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evals.run",
        description="Run Agent Harness v2 Eval Suite v1 on a JSON/JSONL golden dataset.",
    )
    parser.add_argument("--dataset", required=True, help="Path to golden dataset (.jsonl or .json)")
    parser.add_argument("--min-routing-acc", type=float, default=0.8)
    parser.add_argument("--min-tool-f1", type=float, default=0.0)
    parser.add_argument("--min-answer-score", type=float, default=0.7)
    parser.add_argument("--max-latency-ms", type=float, default=15.0)
    parser.add_argument("--use-judge", action="store_true", help="Enable LLM-as-a-Judge scoring")
    parser.add_argument("--json-out", default="", help="Optional path to write full JSON report")
    return parser


async def _run_cli(args: argparse.Namespace) -> int:
    cases = load_eval_cases(args.dataset)
    if not cases:
        print("No eval cases found in dataset.", file=sys.stderr)
        return 1

    thresholds = EvalThresholds(
        min_routing_accuracy=args.min_routing_acc,
        min_tool_f1=args.min_tool_f1,
        min_answer_score=args.min_answer_score,
        max_avg_routing_latency_ms=args.max_latency_ms,
    )

    judge: AnswerJudge | None = None
    gateway = None
    if args.use_judge:
        from app.core.config import get_settings
        from app.llm.gateway import TieredLLMGateway, load_llm_tiers_from_settings

        settings = get_settings()
        tiers = load_llm_tiers_from_settings(settings)
        if not tiers:
            print("ERROR: --use-judge requires at least one LLM tier configured in environment.", file=sys.stderr)
            return 1
        gateway = TieredLLMGateway(tiers)
        judge = LLMAsJudge(gateway, pass_threshold=thresholds.min_answer_score)

    try:
        report = await run_eval_suite(cases, judge=judge, thresholds=thresholds)
    finally:
        if gateway is not None:
            await gateway.aclose()

    print(format_eval_report(report))

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    return 0 if report.overall_passed else 1


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run_cli(args)))


if __name__ == "__main__":
    main()
