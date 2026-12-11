"""Receipts, roll-ups and anomaly flags.

Money rules, stated once and applied everywhere:

- A total is the sum of lines that have a cost (logged or priced).
  Unpriced token lines are counted and reported next to every total they
  would have changed, never silently folded in as zero-cost work.
- Tool roll-ups count calls, tasks and errors. They do **not** attribute
  LLM dollars to tools: a model call that requested three tools did not
  spend a third of its cost on each, and pretending otherwise makes
  pretty, wrong charts.
- Durations: ``active_s`` sums the durations lines reported;
  ``wall_clock_s`` is first-to-last timestamp. They answer different
  questions and are never mixed.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from .ingest import UNNAMED_TOOL
from .models import Event, Thresholds


def _cost(events: list[Event]) -> float:
    return sum(e.cost or 0.0 for e in events)


def _unpriced(events: list[Event]) -> int:
    return sum(1 for e in events if e.cost_source == "unpriced")


@dataclass
class Receipt:
    task_id: str
    task_name: str
    events: list[Event]
    flags: list[dict] = field(default_factory=list)

    @property
    def cost(self) -> float:
        return _cost(self.events)

    @property
    def unpriced_calls(self) -> int:
        return _unpriced(self.events)

    @property
    def input_tokens(self) -> int:
        return sum(e.input_tokens for e in self.events)

    @property
    def output_tokens(self) -> int:
        return sum(e.output_tokens for e in self.events)

    @property
    def cached_tokens(self) -> int:
        return sum(e.cached_tokens for e in self.events)

    @property
    def total_tokens(self) -> int:
        return sum(e.total_tokens for e in self.events)

    @property
    def llm_calls(self) -> int:
        return sum(1 for e in self.events if e.is_llm_call)

    @property
    def tool_counts(self) -> Counter:
        return Counter(t for e in self.events for t in e.tools)

    @property
    def tool_calls(self) -> int:
        return sum(len(e.tools) for e in self.events)

    @property
    def errors(self) -> list[Event]:
        return [e for e in self.events if e.error]

    @property
    def retries(self) -> int:
        return sum(e.retries for e in self.events)

    @property
    def active_s(self) -> float | None:
        known = [e.duration_s for e in self.events if e.duration_s is not None]
        return sum(known) if known else None

    @property
    def started(self) -> datetime | None:
        stamps = [e.timestamp for e in self.events if e.timestamp]
        return min(stamps, key=lambda s: s.replace(tzinfo=None)) if stamps else None

    @property
    def ended(self) -> datetime | None:
        stamps = [e.timestamp for e in self.events if e.timestamp]
        return max(stamps, key=lambda s: s.replace(tzinfo=None)) if stamps else None

    @property
    def wall_clock_s(self) -> float | None:
        if not self.started or not self.ended or self.started == self.ended:
            return None
        return (self.ended.replace(tzinfo=None)
                - self.started.replace(tzinfo=None)).total_seconds()

    @property
    def models(self) -> list[dict]:
        by: dict[str, list[Event]] = defaultdict(list)
        for e in self.events:
            if e.model or e.has_tokens:
                by[e.model or "(unknown model)"].append(e)
        rows = [{
            "model": model,
            "calls": len(evs),
            "input_tokens": sum(e.input_tokens for e in evs),
            "output_tokens": sum(e.output_tokens for e in evs),
            "cached_tokens": sum(e.cached_tokens for e in evs),
            "total_tokens": sum(e.total_tokens for e in evs),
            "cost": round(_cost(evs), 6),
            "unpriced_calls": _unpriced(evs),
        } for model, evs in by.items()]
        return sorted(rows, key=lambda r: -r["cost"])

    @property
    def cost_sources(self) -> dict[str, int]:
        return dict(Counter(e.cost_source for e in self.events
                            if e.cost_source != "none"))

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "task_name": self.task_name or None,
            "started": self.started.isoformat() if self.started else None,
            "ended": self.ended.isoformat() if self.ended else None,
            "events": len(self.events),
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "tools": dict(self.tool_counts.most_common()),
            "models": self.models,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
            "total_tokens": self.total_tokens,
            "cost": round(self.cost, 6),
            "cost_sources": self.cost_sources,
            "unpriced_calls": self.unpriced_calls,
            "errors": [{"source": e.source, "line": e.line, "error": e.error,
                        "model": e.model or None, "tools": e.tools}
                       for e in self.errors],
            "error_count": len(self.errors),
            "retries": self.retries,
            "active_s": round(self.active_s, 3) if self.active_s is not None else None,
            "wall_clock_s": (round(self.wall_clock_s, 3)
                             if self.wall_clock_s is not None else None),
            "flags": self.flags,
        }


def build_receipts(events: list[Event]) -> list[Receipt]:
    by: dict[str, list[Event]] = defaultdict(list)
    for e in events:
        by[e.task_id].append(e)
    receipts = []
    for task_id, evs in by.items():
        evs = sorted(evs, key=lambda e: (
            e.timestamp.replace(tzinfo=None) if e.timestamp else datetime.min,
            e.source, e.line))
        name = next((e.task_name for e in evs if e.task_name), "")
        receipts.append(Receipt(task_id=task_id, task_name=name, events=evs))
    return sorted(receipts, key=lambda r: -r.cost)


def _max_consecutive(receipt: Receipt, tool: str) -> int:
    best = run = 0
    for e in receipt.events:
        if tool in e.tools:
            run += e.tools.count(tool)
            best = max(best, run)
        elif e.tools or e.is_llm_call:
            run = 0
    return best


def flag_anomalies(receipts: list[Receipt],
                   thresholds: Thresholds | None = None) -> list[dict]:
    """Attach flags to receipts; return the flat flag list.

    Flags are questions, not verdicts: a research agent *should* search
    twelve times. Each flag carries the counts behind it so a human can
    dismiss it in seconds.
    """
    t = thresholds or Thresholds()
    flags: list[dict] = []
    total = sum(r.cost for r in receipts)
    costs = [r.cost for r in receipts if r.cost > 0]
    median = statistics.median(costs) if costs else 0.0

    def add(receipt: Receipt, kind: str, detail: str, **evidence) -> None:
        flag = {"type": kind, "task_id": receipt.task_id,
                "detail": detail, "evidence": evidence}
        receipt.flags.append(flag)
        flags.append(flag)

    for r in receipts:
        for tool, count in r.tool_counts.most_common():
            if tool == UNNAMED_TOOL:
                continue
            consecutive = _max_consecutive(r, tool)
            if count >= t.loop_tool_calls or consecutive >= t.loop_consecutive:
                add(r, "runaway_tool_loop",
                    f"{tool} called {count} times in one task "
                    f"({consecutive} back to back at the worst stretch) — "
                    "check for a loop with no exit condition, a tool whose "
                    "output the model keeps rejecting, or a missing "
                    "max-steps cap",
                    tool=tool, calls=count, max_consecutive=consecutive,
                    task_cost=round(r.cost, 6))
        trouble = r.retries + len(r.errors)
        if trouble >= t.retry_storm:
            add(r, "retry_storm",
                f"{r.retries} retries and {len(r.errors)} errors in one task "
                "— you are probably paying for the same step repeatedly; "
                "check backoff, timeouts and whether the failing call is "
                "retryable at all",
                retries=r.retries, errors=len(r.errors),
                error_samples=[e.error for e in r.errors[:3]],
                task_cost=round(r.cost, 6))
        if r.cost > 0 and len(receipts) >= 3:  # with 2 tasks one always "dominates"
            share = 100 * r.cost / total if total else 0.0
            multiple = r.cost / median if median else 0.0
            if multiple >= t.expensive_multiple or share >= t.expensive_share_pct:
                add(r, "expensive_task",
                    f"{share:.1f}% of the whole bill"
                    + (f", {multiple:.1f}x the median task" if median else "")
                    + " — the first receipt to read before optimising "
                      "anything else",
                    task_cost=round(r.cost, 6), share_pct=round(share, 1),
                    median_task_cost=round(median, 6),
                    multiple_of_median=round(multiple, 2))
        if r.errors and r.cost > 0 and r.events and r.events[-1].error:
            add(r, "paid_and_failed",
                "the task's last logged step is an error, so this spend may "
                "have bought nothing — confirm whether a later run "
                "recovered it before counting it as waste",
                task_cost=round(r.cost, 6), last_error=r.events[-1].error)
        if r.unpriced_calls:
            models = sorted({e.model or "(unknown model)" for e in r.events
                             if e.cost_source == "unpriced"})
            add(r, "unpriced_calls",
                f"{r.unpriced_calls} token-bearing call(s) have no logged "
                f"cost and no pricing-table entry ({', '.join(models)}), so "
                "this receipt's total is a floor, not the bill",
                unpriced_calls=r.unpriced_calls, models=models)
    return flags


def rollup(events: list[Event], key: str) -> list[dict]:
    """Roll up by 'model' or 'day'. (Tasks are receipts; tools have no dollars.)"""
    by: dict[str, list[Event]] = defaultdict(list)
    for e in events:
        name = (e.model or "(unknown model)") if key == "model" else e.day
        if key == "model" and not (e.model or e.has_tokens):
            continue
        by[name].append(e)
    rows = [{
        key: name,
        "events": len(evs),
        "llm_calls": sum(1 for e in evs if e.is_llm_call),
        "tasks": len({e.task_id for e in evs}),
        "input_tokens": sum(e.input_tokens for e in evs),
        "output_tokens": sum(e.output_tokens for e in evs),
        "cached_tokens": sum(e.cached_tokens for e in evs),
        "total_tokens": sum(e.total_tokens for e in evs),
        "tool_calls": sum(len(e.tools) for e in evs),
        "errors": sum(1 for e in evs if e.error),
        "retries": sum(e.retries for e in evs),
        "cost": round(_cost(evs), 6),
        "unpriced_calls": _unpriced(evs),
    } for name, evs in by.items()]
    return sorted(rows, key=lambda r: r[key]) if key == "day" \
        else sorted(rows, key=lambda r: -r["cost"])


def tool_rollup(events: list[Event]) -> list[dict]:
    by: dict[str, dict] = {}
    for e in events:
        for tool in e.tools:
            row = by.setdefault(tool, {"tool": tool, "calls": 0, "tasks": set(),
                                       "errors_on_calling_lines": 0})
            row["calls"] += 1
            row["tasks"].add(e.task_id)
            if e.error:
                row["errors_on_calling_lines"] += 1
    rows = [{"tool": r["tool"], "calls": r["calls"], "tasks": len(r["tasks"]),
             "errors_on_calling_lines": r["errors_on_calling_lines"]}
            for r in by.values()]
    return sorted(rows, key=lambda r: -r["calls"])


def summarise(events: list[Event], receipts: list[Receipt],
              flags: list[dict], files: list[str], skipped: list[str],
              currency: str = "USD", top: int = 5) -> dict:
    stamps = [e.timestamp for e in events if e.timestamp]
    costs = [r.cost for r in receipts if r.cost > 0]
    return {
        "files": files,
        "currency": currency,
        "events": len(events),
        "skipped_lines": skipped,
        "tasks": len(receipts),
        "llm_calls": sum(1 for e in events if e.is_llm_call),
        "tool_calls": sum(len(e.tools) for e in events),
        "input_tokens": sum(e.input_tokens for e in events),
        "output_tokens": sum(e.output_tokens for e in events),
        "cached_tokens": sum(e.cached_tokens for e in events),
        "total_tokens": sum(e.total_tokens for e in events),
        "errors": sum(1 for e in events if e.error),
        "retries": sum(e.retries for e in events),
        "total_cost": round(_cost(events), 6),
        "cost_sources": dict(Counter(e.cost_source for e in events
                                     if e.cost_source != "none")),
        "unpriced_calls": _unpriced(events),
        "median_task_cost": round(statistics.median(costs), 6) if costs else 0.0,
        "date_range": ([min(s.replace(tzinfo=None) for s in stamps).date().isoformat(),
                        max(s.replace(tzinfo=None) for s in stamps).date().isoformat()]
                       if stamps else None),
        "most_expensive_tasks": [
            {"task_id": r.task_id, "task_name": r.task_name or None,
             "cost": round(r.cost, 6),
             "share_pct": round(100 * r.cost / _cost(events), 1) if _cost(events) else 0.0,
             "total_tokens": r.total_tokens, "llm_calls": r.llm_calls,
             "tool_calls": r.tool_calls, "errors": len(r.errors)}
            for r in receipts[:top] if r.cost > 0],
        "anomalies": flags,
        "by_model": rollup(events, "model"),
        "by_day": rollup(events, "day"),
        "by_tool": tool_rollup(events),
        "by_task": [{"task_id": r.task_id, "task_name": r.task_name or None,
                     "cost": round(r.cost, 6), "total_tokens": r.total_tokens,
                     "llm_calls": r.llm_calls, "tool_calls": r.tool_calls,
                     "errors": len(r.errors), "retries": r.retries,
                     "unpriced_calls": r.unpriced_calls} for r in receipts],
        "receipts": [r.to_dict() for r in receipts],
    }
