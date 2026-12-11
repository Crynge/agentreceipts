"""The ``agentreceipts`` command line.

Exit codes: 0 = fine, 1 = could not read/parse the input,
2 = a budget gate (--max-cost / --max-task-cost) was exceeded.
The report is printed either way, so a CI log shows *what* blew the budget.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .ai import explain
from .analysis import build_receipts, flag_anomalies, summarise
from .ingest import IngestError, load_many
from .models import Thresholds
from .pricing import (PRICING_TEMPLATE, PricingError, apply_pricing,
                      load_pricing)
from .report import RENDERERS, money

GROUPS = ("task", "model", "day", "tool")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentreceipts",
        description="Cost and audit receipts for AI agent / LLM run logs "
                    "(JSONL, JSON, CSV). Local only, no provider keys, "
                    "no network. Prices come from your logs or your own "
                    "pricing file — none are built in.")
    parser.add_argument("--version", action="version",
                        version=f"agentreceipts {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    report = sub.add_parser("report", help="receipts, roll-ups and anomaly "
                                           "flags for one or more log files")
    report.add_argument("files", nargs="+",
                        help="agent/LLM run log(s): .jsonl, .ndjson, .json, .csv")
    report.add_argument("--pricing",
                        help="your pricing JSON (see `agentreceipts "
                             "pricing-template`); without it, only costs "
                             "already in the logs are counted")
    report.add_argument("--prefer-pricing", action="store_true",
                        help="price from the table even when a line carries "
                             "its own logged cost (default: logged wins)")
    report.add_argument("--format", choices=sorted(RENDERERS), default="terminal")
    report.add_argument("--json", action="store_true",
                        help="shortcut for --format json")
    report.add_argument("--output", "-o", help="write the report here instead of stdout")
    report.add_argument("--currency",
                        help="currency code for display (default: the pricing "
                             "file's currency, else USD)")
    report.add_argument("--task", action="append", default=[], metavar="TASK_ID",
                        help="only this task (repeatable)")
    report.add_argument("--summary-only", action="store_true",
                        help="totals, roll-ups and flags, no per-task receipts")
    report.add_argument("--limit", type=int,
                        help="show at most this many receipts (most expensive first)")
    report.add_argument("--top", type=int, default=5,
                        help="how many tasks in 'most expensive' (default 5)")
    report.add_argument("--group-by", default=",".join(GROUPS), metavar="LIST",
                        help="comma-separated roll-ups to show: task,model,day,tool")
    report.add_argument("--max-cost", type=float, metavar="AMOUNT",
                        help="budget gate: exit 2 if the total cost exceeds this")
    report.add_argument("--max-task-cost", type=float, metavar="AMOUNT",
                        help="budget gate: exit 2 if any single task exceeds this")
    report.add_argument("--loop-threshold", type=int,
                        help="same tool this many times in one task = loop flag "
                             f"(default {Thresholds.loop_tool_calls})")
    report.add_argument("--retry-threshold", type=int,
                        help="retries+errors in one task = retry-storm flag "
                             f"(default {Thresholds.retry_storm})")
    report.add_argument("--strict", action="store_true",
                        help="fail on malformed log lines instead of skipping them")
    report.add_argument("--explain", action="store_true",
                        help="OPTIONAL bring-your-own-key AI summary: where the "
                             "money went and what to cut first. Uses "
                             "AGENTRECEIPTS_LLM_API_KEY (or OPENAI_API_KEY) with "
                             "AGENTRECEIPTS_LLM_BASE_URL / _MODEL, or a local "
                             "model with --ollama. No key = skipped with one "
                             "line; the core report never needs one")
    report.add_argument("--ollama", action="store_true",
                        help="use a local Ollama for --explain (no key, nothing "
                             "leaves your machine; model from "
                             "AGENTRECEIPTS_LLM_MODEL)")

    template = sub.add_parser("pricing-template",
                              help="print a pricing JSON to edit (placeholder "
                                   "rates — replace them with your own)")
    template.add_argument("--output", "-o", help="write it here instead of stdout")
    return parser


def _run_report(args: argparse.Namespace) -> int:
    groups = tuple(g.strip().lower() for g in args.group_by.split(",") if g.strip())
    unknown = [g for g in groups if g not in GROUPS]
    if unknown:
        raise IngestError(f"unknown --group-by value(s): {', '.join(unknown)} "
                          f"(choose from {', '.join(GROUPS)})")
    result = load_many(args.files, strict=args.strict)
    table = load_pricing(args.pricing) if args.pricing else None
    events = apply_pricing(result.events, table, prefer_pricing=args.prefer_pricing)
    if args.task:
        wanted = set(args.task)
        events = [e for e in events if e.task_id in wanted]
        if not events:
            seen = sorted({e.task_id for e in result.events})
            raise IngestError(f"no events for task(s) {', '.join(args.task)}. "
                              f"Tasks in the log: {', '.join(seen[:20])}"
                              + (" …" if len(seen) > 20 else ""))
    receipts = build_receipts(events)
    thresholds = Thresholds()
    if args.loop_threshold is not None:
        thresholds.loop_tool_calls = args.loop_threshold
    if args.retry_threshold is not None:
        thresholds.retry_storm = args.retry_threshold
    flags = flag_anomalies(receipts, thresholds)
    currency = args.currency or (table.currency if table else "USD")
    summary = summarise(events, receipts, flags, result.files, result.skipped,
                        currency=currency, top=max(0, args.top))
    ai_note = ""
    if args.explain or args.ollama:
        text_ai, ai_note = explain(summary, ollama=args.ollama)
        summary["ai_explanation"] = text_ai
        summary["ai_note"] = ai_note
        if text_ai is None:
            print(f"agentreceipts: {ai_note}", file=sys.stderr)
            ai_note = ""
    fmt = "json" if args.json else args.format
    text = RENDERERS[fmt](summary, show_receipts=not args.summary_only,
                          limit=args.limit, groups=groups)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)

    breaches = []
    if args.max_cost is not None and summary["total_cost"] > args.max_cost:
        breaches.append(f"total {money(summary['total_cost'], currency)} "
                        f"exceeds --max-cost {money(args.max_cost, currency)}")
    if args.max_task_cost is not None:
        for r in receipts:
            if r.cost > args.max_task_cost:
                breaches.append(f"task {r.task_id} at {money(r.cost, currency)} "
                                f"exceeds --max-task-cost "
                                f"{money(args.max_task_cost, currency)}")
    if summary["unpriced_calls"] and (args.max_cost is not None
                                      or args.max_task_cost is not None):
        print(f"agentreceipts: warning — {summary['unpriced_calls']} call(s) "
              "are unpriced, so the budget gate saw a floor, not the bill",
              file=sys.stderr)
    for breach in breaches:
        print(f"agentreceipts: BUDGET EXCEEDED — {breach}", file=sys.stderr)
    return 2 if breaches else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "pricing-template":
            text = json.dumps(PRICING_TEMPLATE, indent=2) + "\n"
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
                print(f"wrote {args.output} — replace every placeholder rate "
                      "with your provider's actual prices before trusting a "
                      "single number", file=sys.stderr)
            else:
                sys.stdout.write(text)
            return 0
        return _run_report(args)
    except (IngestError, PricingError, OSError) as exc:
        print(f"agentreceipts: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
