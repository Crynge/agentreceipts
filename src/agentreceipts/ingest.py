"""Tolerant ingestion of agent / LLM run logs (JSONL, JSON, CSV).

There is no standard agent log format, so this module maps the shapes
people actually emit onto one :class:`~agentreceipts.models.Event`:

- OpenAI-style:    ``usage.prompt_tokens`` / ``completion_tokens``,
  ``usage.prompt_tokens_details.cached_tokens``, ``tool_calls[].function.name``
- Anthropic-style: ``usage.input_tokens`` / ``output_tokens``,
  ``cache_read_input_tokens``, ``cache_creation_input_tokens``,
  ``content[].type == "tool_use"``
- Generic flat:    ``tokens_in``, ``cost_usd``, ``tool``, ``duration_ms`` …
- Nested wrappers: the payload under ``response`` / ``data`` / ``result``,
  task ids under ``metadata``

Keys are matched case-insensitively with spaces/punctuation folded to
underscores, so a CSV header like ``Prompt Tokens`` works too. Unknown
fields are ignored, never fatal. Malformed lines are skipped and reported
(``--strict`` makes them an error instead).
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Event, IngestResult

UNNAMED_TOOL = "(unnamed tool)"


class IngestError(ValueError):
    pass


def _norm_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")


def _norm(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {_norm_key(k): _norm(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_norm(v) for v in obj]
    return obj


def _first(d: dict, *keys: str) -> Any:
    for key in keys:
        value = d.get(key)
        if value is not None and value != "":
            return value
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").replace("_", "")
        cleaned = re.sub(r"^[$£€₹]\s?", "", cleaned)
        if cleaned in ("", "-", "--", "null", "None", "n/a", "N/A"):
            return None
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _int(value: Any) -> int:
    n = _number(value)
    return int(round(n)) if n is not None else 0


def _text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value).strip()


def parse_timestamp(value: Any) -> datetime | None:
    """ISO 8601 (with or without Z/offset), common date strings, epoch s/ms."""
    n = _number(value) if not isinstance(value, str) or re.fullmatch(
        r"\d+(\.\d+)?", value.strip()) else None
    if n is not None:
        if n > 1e11:        # milliseconds
            n /= 1000.0
        if 1e8 < n < 4e9:   # plausible epoch seconds, not a year or an id
            return datetime.fromtimestamp(n, tz=timezone.utc)
        return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    iso = text.replace("Z", "+00:00") if text.endswith("Z") else text
    try:
        return datetime.fromisoformat(iso)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S",
                "%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S", "%Y-%m-%d",
                "%d-%b-%Y %H:%M:%S", "%b %d, %Y %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _duration_s(d: dict, start: datetime | None) -> float | None:
    for key in ("duration_ms", "latency_ms", "elapsed_ms", "response_time_ms",
                "time_ms", "wall_ms"):
        n = _number(d.get(key))
        if n is not None:
            return n / 1000.0
    for key in ("duration_s", "duration_seconds", "latency_s", "elapsed_s",
                "seconds", "response_time_s"):
        n = _number(d.get(key))
        if n is not None:
            return n
    raw = _first(d, "duration", "latency", "elapsed", "response_time",
                 "wall_time", "took")
    if isinstance(raw, str):
        m = re.fullmatch(r"\s*([\d.]+)\s*(ms|s|sec|secs|seconds|m|min)?\s*", raw)
        if m:
            n, unit = float(m.group(1)), m.group(2) or "s"
            return n / 1000.0 if unit == "ms" else n * 60 if unit in ("m", "min") else n
    elif _number(raw) is not None:
        return _number(raw)  # bare duration/latency: seconds, documented
    end = parse_timestamp(_first(d, "ended_at", "end_time", "finished_at",
                                 "completed_at", "end", "stop_time"))
    if start and end:
        try:
            delta = (end - start).total_seconds()
        except TypeError:  # one aware, one naive
            delta = (end.replace(tzinfo=None) - start.replace(tzinfo=None)).total_seconds()
        if delta >= 0:
            return delta
    return None


def _tools(d: dict) -> list[str]:
    tools: list[str] = []

    def add(name: Any) -> None:
        text = _text(name)
        if text:
            tools.append(text)

    def from_item(item: Any) -> None:
        if isinstance(item, str):
            add(item)
        elif isinstance(item, dict):
            fn = item.get("function") if isinstance(item.get("function"), dict) else {}
            add(_first(item, "name", "tool", "tool_name") or fn.get("name")
                or UNNAMED_TOOL)

    raw_calls = _first(d, "tool_calls", "toolcalls", "calls")
    if isinstance(raw_calls, list):
        for item in raw_calls:
            from_item(item)
    elif _number(raw_calls) is not None and not isinstance(raw_calls, bool):
        tools.extend([UNNAMED_TOOL] * max(0, _int(raw_calls)))
    elif isinstance(raw_calls, str) and raw_calls.strip():
        for part in re.split(r"[;|]", raw_calls):
            add(part)

    raw_tools = d.get("tools")
    if isinstance(raw_tools, list):
        for item in raw_tools:
            from_item(item)
    elif isinstance(raw_tools, str):
        for part in re.split(r"[;|]", raw_tools):
            add(part)

    single = _first(d, "tool_call", "function_call")
    if single is not None and not tools:
        from_item(single if not isinstance(single, str) else single)

    # Anthropic content blocks: [{"type": "tool_use", "name": "web_search"}]
    content = d.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and _text(block.get("type")) in (
                    "tool_use", "tool_call", "function_call"):
                add(block.get("name") or UNNAMED_TOOL)

    if not tools:
        name = _text(_first(d, "tool_name", "tool", "function_name", "action"))
        # `action` alone is only a tool when the line says it is one.
        if name and (_first(d, "tool_name", "tool", "function_name")
                     or "tool" in _text(_first(d, "type", "event", "event_type", "kind"))):
            tools.extend(x.strip() for x in re.split(r"[;|]", name) if x.strip())
    return tools


def _error(d: dict) -> str:
    err = _first(d, "error", "error_message", "exception", "failure")
    if isinstance(err, dict):
        return _text(_first(err, "message", "type", "code")) or "error"
    if isinstance(err, str) and err.strip().lower() not in ("", "null", "none", "false"):
        return err.strip()
    if err is True:
        return _text(d.get("error_type")) or "error"
    status = _text(_first(d, "status", "outcome", "result_status")).lower()
    if status in ("error", "failed", "failure", "timeout", "timed_out",
                  "cancelled", "canceled", "exception"):
        return _text(d.get("error_type")) or status
    for key in ("success", "ok", "succeeded"):
        if d.get(key) is False or _text(d.get(key)).lower() == "false":
            return _text(d.get("error_type")) or f"{key}=false"
    code = _number(_first(d, "status_code", "http_status", "response_code"))
    if code is not None and code >= 400:
        return f"HTTP {int(code)}"
    return ""


def _retries(d: dict) -> int:
    explicit = _first(d, "retry_count", "retries", "num_retries", "retry_attempts")
    if _number(explicit) is not None:
        return max(0, _int(explicit))
    if d.get("retry") is True or d.get("is_retry") is True or \
            _text(_first(d, "retry", "is_retry")).lower() == "true":
        return 1
    attempt = _number(_first(d, "attempt", "attempt_number", "try_number"))
    return 1 if attempt is not None and attempt > 1 else 0


def event_from_dict(raw: dict, source: str, line: int) -> Event:
    d = _norm(raw)
    # Unwrap common envelopes; top-level fields win over nested ones.
    merged: dict = {}
    for container in ("response", "data", "result", "payload", "message", "llm"):
        inner = d.get(container)
        if isinstance(inner, dict):
            merged.update(inner)
    metadata = d.get("metadata") if isinstance(d.get("metadata"), dict) else {}
    merged.update({k: v for k, v in metadata.items() if k not in merged})
    merged.update({k: v for k, v in d.items()
                   if k not in ("response", "data", "result", "payload")})
    d = merged
    usage = d.get("usage") if isinstance(d.get("usage"), dict) else {}
    tokens = d.get("tokens") if isinstance(d.get("tokens"), dict) else {}
    u = {**tokens, **usage}  # usage wins

    def tok(*keys: str) -> Any:
        value = _first(u, *keys)
        return value if value is not None else _first(d, *keys)

    ev = Event(source=source, line=line)
    ev.task_id = _text(_first(
        d, "task_id", "task", "run_id", "run", "trace_id", "trace",
        "session_id", "session", "job_id", "job", "workflow_id",
        "workflow", "agent_run_id", "conversation_id", "thread_id")) \
        or _text(_first(d, "task_name", "name", "label")) or "(no task id)"
    ev.task_name = _text(_first(d, "task_name", "task_label", "label", "title"))
    ev.timestamp = parse_timestamp(_first(
        d, "timestamp", "ts", "time", "created_at", "started_at",
        "start_time", "datetime", "date", "at", "created", "start"))
    ev.model = _text(_first(d, "model", "model_name", "llm_model", "engine",
                            "deployment", "model_id"))
    ev.provider = _text(_first(d, "provider", "vendor", "api_provider"))
    ev.event_type = _text(_first(d, "event_type", "event", "type", "kind", "step_type"))

    ev.input_tokens = _int(tok("prompt_tokens", "input_tokens", "tokens_in",
                               "input", "prompt", "input_token_count",
                               "prompt_token_count", "in_tokens", "tokens_input"))
    ev.output_tokens = _int(tok("completion_tokens", "output_tokens",
                                "tokens_out", "output", "completion",
                                "output_token_count", "completion_token_count",
                                "out_tokens", "tokens_output", "generated_tokens"))
    cache_read = tok("cache_read_input_tokens", "cache_read_tokens")
    if cache_read is not None:
        ev.cached_tokens, ev.cached_included = _int(cache_read), False
    else:
        details = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
        cached = _first(details, "cached_tokens", "cache_read") \
            if isinstance(details, dict) else None
        if cached is None:
            cached = tok("cached_tokens", "cached_input_tokens", "cache_hits")
        ev.cached_tokens, ev.cached_included = _int(cached), True
    ev.cache_write_tokens = _int(tok("cache_creation_input_tokens",
                                     "cache_write_tokens", "cache_creation_tokens"))
    out_details = u.get("completion_tokens_details") or u.get("output_tokens_details") or {}
    ev.reasoning_tokens = _int(
        (_first(out_details, "reasoning_tokens") if isinstance(out_details, dict) else None)
        or tok("reasoning_tokens", "thinking_tokens"))
    if not ev.input_tokens and not ev.output_tokens:
        ev.total_only_tokens = _int(tok("total_tokens", "tokens_total",
                                        "token_count", "total_token_count"))

    ev.tools = _tools(d)
    ev.duration_s = _duration_s(d, ev.timestamp)
    ev.error = _error(d)
    ev.retries = _retries(d)

    cost = _first(d, "cost_usd", "total_cost", "cost", "amount_usd",
                  "spend_usd", "spend", "price_usd", "charge", "billed")
    if cost is None:
        cost = _first(u, "cost_usd", "cost", "total_cost")
    if isinstance(cost, dict):
        cost = _first(cost, "total", "usd", "amount", "value")
    ev.logged_cost = _number(cost)
    return ev


def _load_jsonl(text: str, name: str, strict: bool) -> tuple[list[Event], list[str]]:
    events, skipped = [], []
    for i, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            if strict:
                raise IngestError(f"{name} line {i}: invalid JSON ({exc.msg})") from exc
            skipped.append(f"{name} line {i}: invalid JSON ({exc.msg})")
            continue
        if isinstance(obj, list):
            events.extend(event_from_dict(o, name, i) for o in obj if isinstance(o, dict))
        elif isinstance(obj, dict):
            events.append(event_from_dict(obj, name, i))
        else:
            skipped.append(f"{name} line {i}: not a JSON object")
    return events, skipped


def _load_json(text: str, name: str) -> list[Event]:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IngestError(f"{name}: invalid JSON ({exc.msg}). "
                          "If it is one object per line, rename it .jsonl") from exc
    if isinstance(obj, dict):
        for key in ("events", "logs", "runs", "records", "data", "items", "traces"):
            if isinstance(obj.get(key), list):
                obj = obj[key]
                break
        else:
            obj = [obj]
    if not isinstance(obj, list):
        raise IngestError(f"{name}: expected a JSON array of log objects")
    return [event_from_dict(o, name, i) for i, o in enumerate(obj, 1)
            if isinstance(o, dict)]


def _load_csv(text: str, name: str) -> tuple[list[Event], list[str]]:
    sample = "\n".join(text.splitlines()[:5])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        raise IngestError(f"{name}: empty CSV (no header row)")
    known = {"task_id", "task", "run_id", "model", "prompt_tokens",
             "input_tokens", "tokens_in", "completion_tokens",
             "output_tokens", "tokens_out", "cost", "cost_usd", "tool",
             "tool_name", "total_tokens", "timestamp", "ts"}
    headers = {_norm_key(h) for h in reader.fieldnames if h}
    if not headers & known:
        raise IngestError(
            f"{name}: no recognisable log columns. Headers seen: "
            f"{', '.join(h for h in reader.fieldnames if h)}. Expected "
            "something like task_id, timestamp, model, input_tokens, "
            "output_tokens, tool, cost_usd (see README 'Log formats').")
    events, skipped = [], []
    for i, row in enumerate(reader, start=2):
        clean = {k: v for k, v in row.items() if k and v not in (None, "")}
        if not clean:
            continue
        # A usage/tools cell may itself be JSON.
        for key, value in list(clean.items()):
            if isinstance(value, str) and value.strip()[:1] in ("{", "["):
                try:
                    clean[key] = json.loads(value)
                except json.JSONDecodeError:
                    pass
        events.append(event_from_dict(clean, name, i))
    return events, skipped


def load_file(path: str | Path, strict: bool = False) -> tuple[list[Event], list[str]]:
    p = Path(path)
    if not p.exists():
        raise IngestError(f"file not found: {path}")
    raw = p.read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except (UnicodeDecodeError, UnicodeError):
            continue
    suffix = p.suffix.lower()
    if suffix in (".jsonl", ".ndjson", ".log"):
        return _load_jsonl(text, p.name, strict)
    if suffix == ".json":
        # Plenty of ".json" logs are really JSONL. Believe the content.
        stripped = text.lstrip()
        if stripped.startswith("{") and "\n{" in text:
            try:
                json.loads(text)
            except json.JSONDecodeError:
                return _load_jsonl(text, p.name, strict)
        return _load_json(text, p.name), []
    if suffix in (".csv", ".tsv", ".txt"):
        if text.lstrip().startswith("{"):
            return _load_jsonl(text, p.name, strict)
        return _load_csv(text, p.name)
    # Unknown extension: sniff.
    if text.lstrip()[:1] in ("{", "["):
        try:
            return _load_json(text, p.name), []
        except IngestError:
            return _load_jsonl(text, p.name, strict)
    return _load_csv(text, p.name)


def load_many(paths: list[str], strict: bool = False) -> IngestResult:
    result = IngestResult(events=[])
    for path in paths:
        events, skipped = load_file(path, strict=strict)
        result.events.extend(events)
        result.skipped.extend(skipped)
        result.files.append(Path(path).name)
    if not result.events:
        raise IngestError("no log events found in: " + ", ".join(paths)
                          + ("; skipped: " + "; ".join(result.skipped[:5])
                             if result.skipped else ""))
    return result
