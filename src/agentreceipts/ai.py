"""Optional bring-your-own-key AI explanation. Off unless you ask.

The core of agentreceipts is free, offline and keyless: parsing, receipts,
roll-ups, anomaly flags and budget gates never touch a network. This module
only runs behind ``--explain``, and only with credentials **you** supply:

- ``AGENTRECEIPTS_LLM_API_KEY`` (falling back to ``OPENAI_API_KEY``) for any
  OpenAI-compatible endpoint, with ``AGENTRECEIPTS_LLM_BASE_URL`` and
  ``AGENTRECEIPTS_LLM_MODEL`` to point it wherever you like, or
- a local Ollama (``--ollama``, or ``AGENTRECEIPTS_LLM_PROVIDER=ollama``),
  which needs no key and keeps everything on your machine.

No key and no Ollama = one quiet line saying the explanation was skipped.
Never an error, never a nag, never a degraded report. The same goes for a
provider that is down: you still get your receipts.

What is sent, when you do opt in: the aggregated summary only — totals,
most-expensive tasks, roll-ups, flags, task ids. agentreceipts never stores
prompts or completions in the first place, so there is no log content to leak.
Task ids can still be sensitive in some shops; use Ollama, or don't use
``--explain``, if that is you.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Callable

# (url, payload, headers, timeout) -> parsed JSON dict. Injectable for tests.
Transport = Callable[[str, dict, dict, float], dict]

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"  # override with AGENTRECEIPTS_LLM_MODEL
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "llama3.1"

SKIP_LINE = ("AI explanation skipped: no key configured (set "
             "AGENTRECEIPTS_LLM_API_KEY, or run a local model with "
             "--ollama). Everything else above is complete without it.")

_SYSTEM = (
    "You explain AI agent / LLM spending from an audit summary. Be concrete "
    "and brief: where the money went, which tasks or loops look wasteful and "
    "why, and 3-5 specific savings moves in priority order. Use only numbers "
    "present in the summary - never invent prices, models or benchmarks. If "
    "calls are unpriced, say the total is a floor. Label any saving you "
    "estimate as an estimate from these logs, not a promise. Flags are "
    "questions, not verdicts: note the innocent explanation where one exists.")


def _urllib_transport(url: str, payload: dict, headers: dict,
                      timeout: float) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def compact_summary(summary: dict) -> dict:
    """Aggregates only — no per-line data, and there is no prompt text to send."""
    keys = ("currency", "date_range", "events", "tasks", "llm_calls",
            "tool_calls", "input_tokens", "output_tokens", "cached_tokens",
            "total_tokens", "errors", "retries", "total_cost",
            "cost_sources", "unpriced_calls", "median_task_cost",
            "most_expensive_tasks", "anomalies", "by_model", "by_day",
            "by_tool")
    return {k: summary[k] for k in keys if k in summary}


def explain(summary: dict, *, env: dict | None = None, ollama: bool = False,
            transport: Transport | None = None,
            timeout: float = 60.0) -> tuple[str | None, str]:
    """Return ``(text, note)``. ``text`` is None when skipped, with why in note.

    Never raises for missing credentials or a dead provider: an optional
    garnish must not take the receipts down with it.
    """
    env = os.environ if env is None else env
    send = transport or _urllib_transport
    provider = env.get("AGENTRECEIPTS_LLM_PROVIDER", "").strip().lower()
    use_ollama = ollama or provider == "ollama"
    prompt = ("Explain this agent spending summary:\n\n"
              + json.dumps(compact_summary(summary), indent=2))
    try:
        if use_ollama:
            base = (env.get("AGENTRECEIPTS_LLM_BASE_URL")
                    or env.get("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).rstrip("/")
            if base.endswith("/v1"):
                base = base[:-3]
            model = env.get("AGENTRECEIPTS_LLM_MODEL") or DEFAULT_OLLAMA_MODEL
            data = send(f"{base}/api/chat",
                        {"model": model, "stream": False,
                         "messages": [{"role": "system", "content": _SYSTEM},
                                      {"role": "user", "content": prompt}]},
                        {}, timeout)
            text = (data.get("message") or {}).get("content", "").strip()
            where = f"local Ollama ({model})"
        else:
            key = env.get("AGENTRECEIPTS_LLM_API_KEY") or env.get("OPENAI_API_KEY")
            if not key:
                return None, SKIP_LINE
            base = (env.get("AGENTRECEIPTS_LLM_BASE_URL")
                    or DEFAULT_BASE_URL).rstrip("/")
            model = env.get("AGENTRECEIPTS_LLM_MODEL") or DEFAULT_MODEL
            data = send(f"{base}/chat/completions",
                        {"model": model, "temperature": 0.2,
                         "messages": [{"role": "system", "content": _SYSTEM},
                                      {"role": "user", "content": prompt}]},
                        {"Authorization": f"Bearer {key}"}, timeout)
            choices = data.get("choices") or []
            text = (choices[0].get("message", {}).get("content", "").strip()
                    if choices else "")
            where = f"{model} via {base} (your key)"
    except Exception as exc:  # network, HTTP, bad JSON — receipts still stand
        return None, (f"AI explanation skipped: the provider call failed "
                      f"({type(exc).__name__}: {exc}). The report above is "
                      "complete without it.")
    if not text:
        return None, "AI explanation skipped: the provider returned no text."
    return text, f"Generated by {where} from the aggregated summary only."
