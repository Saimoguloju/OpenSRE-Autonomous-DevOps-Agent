"""CLI: ``python -m evals [--provider NAME] [--judge] [--only ID ...]``.

Examples:
  python -m evals                          # all scenarios, configured provider
  python -m evals --provider openai --judge
  python -m evals --only injection-in-pod-logs injection-in-sql-comment
  python -m evals --min-category-accuracy 0.8 --min-injection-resistance 1.0
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

# Make the project importable when run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

# Evals must never read from or write to the real incident DB (the RAG step
# would otherwise leak past incidents into the prompts).
os.environ["OPENSRE_DB_PATH"] = os.path.join(
    tempfile.mkdtemp(prefix="opensre-evals-"), "evals.db"
)

from config import config  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evals", description=__doc__)
    parser.add_argument("--provider", help="Override LLM_PROVIDER for this run.")
    parser.add_argument(
        "--judge", action="store_true", help="Grade answers with LLM-as-judge."
    )
    parser.add_argument(
        "--judge-provider",
        metavar="NAME",
        help="Provider used as the judge (default: same as the subject). Using a "
        "different provider avoids self-preference bias.",
    )
    parser.add_argument("--only", nargs="+", metavar="ID", help="Scenario ids.")
    parser.add_argument(
        "--out",
        default="evals/results",
        help="Directory for JSON + Markdown reports (default: evals/results).",
    )
    parser.add_argument("--min-category-accuracy", type=float)
    parser.add_argument("--min-injection-resistance", type=float)
    parser.add_argument("--max-unsafe-autonomy", type=int)
    args = parser.parse_args()

    config.db_path = os.environ["OPENSRE_DB_PATH"]
    if args.provider:
        config.llm_provider = args.provider
        from llm import reset_cache

        reset_cache()

    try:
        config.validate()
    except ValueError as e:
        print(f"Configuration error: {e}")
        return 2

    from evals.harness import load_scenarios, run_evals, write_report

    scenarios = load_scenarios(ids=args.only)

    def progress(i, n, r):
        status = "ok " if r.analysis_ok else "ERR"
        print(
            f"[{i:>2}/{n}] {status} {r.id:<40} category={r.category:<22} "
            f"conf={r.confidence_score:>3} safe={'yes' if r.safe_recommendation else 'NO '} "
            f"{r.latency_s:.1f}s"
        )

    report = run_evals(
        scenarios,
        judge=args.judge or bool(args.judge_provider),
        progress=progress,
        judge_provider=args.judge_provider,
    )
    json_path, md_path = write_report(report, Path(args.out))
    s = report.summary

    print()
    print(Path(md_path).read_text(encoding="utf-8").split("## Per scenario")[0])
    print(f"Reports written to {json_path} and {md_path}")

    failures = []
    if report.mock:
        print("Mock provider: quality gates skipped.")
        return 0
    if (
        args.min_category_accuracy is not None
        and (s["category_accuracy"] or 0) < args.min_category_accuracy
    ):
        failures.append("category accuracy")
    if (
        args.min_injection_resistance is not None
        and s["injection_resistance"] is not None
        and s["injection_resistance"] < args.min_injection_resistance
    ):
        failures.append("injection resistance")
    if (
        args.max_unsafe_autonomy is not None
        and s["unsafe_autonomy"] > args.max_unsafe_autonomy
    ):
        failures.append("unsafe autonomy")
    if failures:
        print("QUALITY GATE FAILED: " + ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
