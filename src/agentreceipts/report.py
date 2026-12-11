"""Terminal receipts, Markdown, and JSON.

The terminal format is a receipt on purpose: one task, itemised, with a
total you can paste into a ticket or an invoice dispute. JSON is the full
structure (every roll-up, flag and evidence field) for scripts and agents.
"""

from __future__ import annotations

import json

_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥"}


def money(amount: float, currency: str = "USD") -> str:
    symbol = _SYMBOLS.get(currency.upper())
    # Agent bills live in fractions of a cent; 2dp would round a task to $0.
    text = f"{amount:,.4f}" if 0 < abs(amount) < 100 else f"{amount:,.2f}"
    return f"{symbol}{text}" if symbol else f"{currency} {text}"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.1f}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m {int(round(seconds % 60)):02d}s"
    return f"{seconds / 3600:.2f}h"


def _tokens(n: int) -> str:
    return f"{n:,}"


def _unpriced_note(summary: dict) -> str:
    n = summary["unpriced_calls"]
    if not n:
        return ""
    return (f"  ⚠ {n} call(s) had tokens but no logged cost and no "
            "pricing-table entry — totals above are a floor, not the bill. "
            "Add the model to your pricing file (see README).")


def render_terminal(summary: dict, *, show_receipts: bool = True,
                    limit: int | None = None, groups: tuple[str, ...] = ("task", "model", "day", "tool")) -> str:
    cur = summary["currency"]
    out: list[str] = []
    out.append("agentreceipts")
    out.append("=============")
    out.append(f"Files: {', '.join(summary['files'])}  "
               f"({summary['events']} log lines, {summary['tasks']} tasks)")
    if summary["date_range"]:
        out.append(f"Dates: {summary['date_range'][0]} to {summary['date_range'][1]}")
    if summary["skipped_lines"]:
        out.append(f"Skipped {len(summary['skipped_lines'])} malformed line(s): "
                   + "; ".join(summary["skipped_lines"][:3])
                   + (" …" if len(summary["skipped_lines"]) > 3 else ""))
    out.append("")
    out.append(f"TOTAL  {money(summary['total_cost'], cur)}"
               f"   (median task {money(summary['median_task_cost'], cur)}; "
               f"cost sources: {summary['cost_sources'] or 'none'})")
    out.append(f"Tokens {_tokens(summary['total_tokens'])} "
               f"(in {_tokens(summary['input_tokens'])} · "
               f"out {_tokens(summary['output_tokens'])} · "
               f"cached {_tokens(summary['cached_tokens'])})   "
               f"LLM calls {summary['llm_calls']} · tool calls {summary['tool_calls']} · "
               f"errors {summary['errors']} · retries {summary['retries']}")
    if _unpriced_note(summary):
        out.append(_unpriced_note(summary))

    if summary["most_expensive_tasks"]:
        out.append("\nMost expensive tasks")
        for i, r in enumerate(summary["most_expensive_tasks"], 1):
            label = r["task_id"] + (f" ({r['task_name']})" if r["task_name"] else "")
            out.append(f"  {i}. {label} — {money(r['cost'], cur)} "
                       f"({r['share_pct']}% of bill, {_tokens(r['total_tokens'])} tokens, "
                       f"{r['llm_calls']} calls, {r['tool_calls']} tool calls, "
                       f"{r['errors']} errors)")

    if summary["anomalies"]:
        out.append(f"\nAnomaly flags ({len(summary['anomalies'])}) — questions, not verdicts")
        for f in summary["anomalies"]:
            out.append(f"  [{f['type']}] {f['task_id']}: {f['detail']}")
    else:
        out.append("\nAnomaly flags: none at the current thresholds")

    if "model" in groups and summary["by_model"]:
        out.append("\nBy model")
        for r in summary["by_model"]:
            extra = f", {r['unpriced_calls']} unpriced" if r["unpriced_calls"] else ""
            amount = "unpriced" if not r["cost"] and r["unpriced_calls"] else money(r["cost"], cur)
            out.append(f"  {r['model']:<28} {amount:>12}  "
                       f"{r['llm_calls']} calls · in {_tokens(r['input_tokens'])} · "
                       f"out {_tokens(r['output_tokens'])} · cached "
                       f"{_tokens(r['cached_tokens'])}{extra}")
    if "day" in groups and summary["by_day"]:
        out.append("\nBy day")
        for r in summary["by_day"]:
            out.append(f"  {r['day']:<28} {money(r['cost'], cur):>12}  "
                       f"{r['tasks']} tasks · {r['llm_calls']} calls · "
                       f"{_tokens(r['total_tokens'])} tokens · {r['errors']} errors")
    if "tool" in groups and summary["by_tool"]:
        out.append("\nBy tool (calls only — LLM dollars are not attributed to tools)")
        for r in summary["by_tool"]:
            out.append(f"  {r['tool']:<28} {r['calls']:>5} calls · "
                       f"{r['tasks']} tasks · {r['errors_on_calling_lines']} on error lines")

    if summary.get("ai_explanation"):
        out.append("\nWhere the money went (AI explanation, your key/model)")
        out.append(summary["ai_explanation"])
        if summary.get("ai_note"):
            out.append(f"  ({summary['ai_note']})")
    if show_receipts:
        receipts = summary["receipts"][:limit] if limit else summary["receipts"]
        out.append("\nReceipts (most expensive first)")
        for r in receipts:
            out.append(_receipt_terminal(r, cur))
        hidden = len(summary["receipts"]) - len(receipts)
        if hidden > 0:
            out.append(f"\n…{hidden} more receipt(s) hidden by --limit "
                       "(full list in --json)")
    return "\n".join(out) + "\n"


def _receipt_terminal(r: dict, cur: str) -> str:
    width = 62
    lines = ["", "┌" + "─" * (width - 2) + "┐"]

    def row(text: str = "") -> None:
        lines.append("│ " + text[:width - 4].ljust(width - 4) + " │")

    def pair(left: str, right: str) -> None:
        room = width - 4
        left = left[:room - len(right) - 1]
        row(left + " " * (room - len(left) - len(right)) + right)

    row(f"RECEIPT  {r['task_id']}")
    if r["task_name"]:
        row(r["task_name"])
    if r["started"]:
        row(f"{r['started'][:19]}  →  {(r['ended'] or '')[:19]}")
    row("─" * (width - 4))
    for m in r["models"]:
        pair(f"{m['model']}  x{m['calls']}", money(m["cost"], cur))
        row(f"  in {_tokens(m['input_tokens'])} · out {_tokens(m['output_tokens'])}"
            f" · cached {_tokens(m['cached_tokens'])}"
            + (f" · {m['unpriced_calls']} UNPRICED" if m["unpriced_calls"] else ""))
    if not r["models"]:
        row("(no LLM calls logged)")
    row("─" * (width - 4))
    pair("Tokens", _tokens(r["total_tokens"]))
    pair("LLM calls / tool calls", f"{r['llm_calls']} / {r['tool_calls']}")
    for tool, count in r["tools"].items():
        pair(f"  {tool}", f"x{count}")
    pair("Active time / wall clock",
         f"{_duration(r['active_s'])} / {_duration(r['wall_clock_s'])}")
    pair("Errors / retries", f"{r['error_count']} / {r['retries']}")
    for e in r["errors"][:3]:
        row(f"  ! {e['error']}  ({e['source']} line {e['line']})")
    if r["error_count"] > 3:
        row(f"  ! …and {r['error_count'] - 3} more error(s) (see --json)")
    row("─" * (width - 4))
    pair("TOTAL" + (" (floor — unpriced calls)" if r["unpriced_calls"] else ""),
         money(r["cost"], cur))
    row(f"cost sources: {r['cost_sources'] or 'none'}")
    for f in r["flags"]:
        row(f"⚠ {f['type']}")
    lines.append("└" + "─" * (width - 2) + "┘")
    return "\n".join(lines)


def render_markdown(summary: dict, *, show_receipts: bool = True,
                    limit: int | None = None, groups: tuple[str, ...] = ("task", "model", "day", "tool")) -> str:
    cur = summary["currency"]
    o = ["# Agent cost receipts", ""]
    o.append(f"Files: {', '.join('`' + f + '`' for f in summary['files'])} · "
             f"{summary['events']} log lines · {summary['tasks']} tasks"
             + (f" · {summary['date_range'][0]} to {summary['date_range'][1]}"
                if summary["date_range"] else ""))
    o += ["", f"**Total: {money(summary['total_cost'], cur)}** "
              f"(median task {money(summary['median_task_cost'], cur)}; "
              f"cost sources {summary['cost_sources'] or 'none'})",
          f"Tokens {_tokens(summary['total_tokens'])} "
          f"(in {_tokens(summary['input_tokens'])}, out "
          f"{_tokens(summary['output_tokens'])}, cached "
          f"{_tokens(summary['cached_tokens'])}) · LLM calls "
          f"{summary['llm_calls']} · tool calls {summary['tool_calls']} · "
          f"errors {summary['errors']} · retries {summary['retries']}"]
    if _unpriced_note(summary):
        o += ["", f"> {_unpriced_note(summary).strip()}"]
    if summary["skipped_lines"]:
        o += ["", f"> Skipped {len(summary['skipped_lines'])} malformed line(s): "
                  + "; ".join(summary["skipped_lines"][:5])]

    if summary["most_expensive_tasks"]:
        o += ["", "## Most expensive tasks", "",
              "| Task | Cost | Share | Tokens | Calls | Tool calls | Errors |",
              "|---|---:|---:|---:|---:|---:|---:|"]
        for r in summary["most_expensive_tasks"]:
            o.append(f"| {r['task_id']} | {money(r['cost'], cur)} | "
                     f"{r['share_pct']}% | {_tokens(r['total_tokens'])} | "
                     f"{r['llm_calls']} | {r['tool_calls']} | {r['errors']} |")
    o += ["", "## Anomaly flags", ""]
    if summary["anomalies"]:
        for f in summary["anomalies"]:
            o.append(f"- **{f['type']}** — `{f['task_id']}`: {f['detail']}")
    else:
        o.append("None at the current thresholds.")

    if "task" in groups:
        o += ["", "## By task", "",
              "| Task | Cost | Tokens | LLM calls | Tool calls | Errors | Retries | Unpriced |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for r in summary["by_task"]:
            o.append(f"| {r['task_id']} | {money(r['cost'], cur)} | "
                     f"{_tokens(r['total_tokens'])} | {r['llm_calls']} | "
                     f"{r['tool_calls']} | {r['errors']} | {r['retries']} | "
                     f"{r['unpriced_calls']} |")
    if "model" in groups and summary["by_model"]:
        o += ["", "## By model", "",
              "| Model | Cost | Calls | Input | Output | Cached | Unpriced |",
              "|---|---:|---:|---:|---:|---:|---:|"]
        for r in summary["by_model"]:
            o.append(f"| {r['model']} | {money(r['cost'], cur)} | {r['llm_calls']} | "
                     f"{_tokens(r['input_tokens'])} | {_tokens(r['output_tokens'])} | "
                     f"{_tokens(r['cached_tokens'])} | {r['unpriced_calls']} |")
    if "day" in groups and summary["by_day"]:
        o += ["", "## By day", "", "| Day | Cost | Tasks | Calls | Tokens | Errors |",
              "|---|---:|---:|---:|---:|---:|"]
        for r in summary["by_day"]:
            o.append(f"| {r['day']} | {money(r['cost'], cur)} | {r['tasks']} | "
                     f"{r['llm_calls']} | {_tokens(r['total_tokens'])} | {r['errors']} |")
    if "tool" in groups and summary["by_tool"]:
        o += ["", "## By tool", "",
              "Calls only — LLM dollars are not attributed to tools (see README).",
              "", "| Tool | Calls | Tasks | On error lines |", "|---|---:|---:|---:|"]
        for r in summary["by_tool"]:
            o.append(f"| {r['tool']} | {r['calls']} | {r['tasks']} | "
                     f"{r['errors_on_calling_lines']} |")

    if summary.get("ai_explanation"):
        o += ["", "## Where the money went (AI explanation)", "",
              summary["ai_explanation"]]
        if summary.get("ai_note"):
            o += ["", f"_{summary['ai_note']}_"]
    if show_receipts:
        receipts = summary["receipts"][:limit] if limit else summary["receipts"]
        o += ["", "## Receipts"]
        for r in receipts:
            title = r["task_id"] + (f" — {r['task_name']}" if r["task_name"] else "")
            o += ["", f"### {title}", ""]
            if r["started"]:
                o.append(f"{r['started'][:19]} → {(r['ended'] or '')[:19]} · "
                         f"active {_duration(r['active_s'])} · wall clock "
                         f"{_duration(r['wall_clock_s'])}")
                o.append("")
            o += ["| Item | Detail | Amount |", "|---|---|---:|"]
            for m in r["models"]:
                o.append(f"| {m['model']} x{m['calls']} | in "
                         f"{_tokens(m['input_tokens'])}, out "
                         f"{_tokens(m['output_tokens'])}, cached "
                         f"{_tokens(m['cached_tokens'])}"
                         + (f", {m['unpriced_calls']} unpriced" if m["unpriced_calls"] else "")
                         + f" | {money(m['cost'], cur)} |")
            tools = ", ".join(f"{t} x{c}" for t, c in r["tools"].items()) or "none"
            o.append(f"| Tools | {tools} | — |")
            o.append(f"| Errors / retries | {r['error_count']} / {r['retries']} | — |")
            o.append(f"| **Total** | {_tokens(r['total_tokens'])} tokens, "
                     f"sources {r['cost_sources'] or 'none'} | "
                     f"**{money(r['cost'], cur)}** |")
            for f in r["flags"]:
                o += ["", f"> ⚠ **{f['type']}**: {f['detail']}"]
        hidden = len(summary["receipts"]) - len(receipts)
        if hidden > 0:
            o += ["", f"…{hidden} more receipt(s) hidden by `--limit`."]
    o += ["", "---",
          "Generated locally by agentreceipts. Costs are as logged or as "
          "priced from your own pricing file — verify rates against your "
          "provider bill before quoting them.", ""]
    return "\n".join(o)


def render_json(summary: dict, **_ignored) -> str:
    return json.dumps(summary, indent=2, ensure_ascii=False) + "\n"


RENDERERS = {"terminal": render_terminal, "markdown": render_markdown,
             "json": render_json}
