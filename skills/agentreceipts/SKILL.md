---
name: agentreceipts
description: Turn AI agent / LLM run logs (JSONL, JSON, CSV) into cost and audit receipts — tokens in/out/cached, per-task cost, models, tool calls, duration, errors, roll-ups by task/model/day/tool, runaway tool loops, retry storms, most expensive tasks, budget gates. Use when the user shares agent or LLM logs, asks what a run/task/agent cost, why an API bill spiked, which task is expensive, whether something is looping, or wants a per-client cost breakdown. Local and free; no API keys needed.
---

# agentreceipts

Run the local `agentreceipts` CLI (this repo) on the user's logs and brief
them from its JSON. Never eyeball a JSONL file and estimate costs when the
tool can count tokens and cite lines.

## Running it

From the repo root (no install, dependencies or keys needed):

```bash
PYTHONPATH=src python3 -m agentreceipts report <runs.jsonl> --json
# with the user's pricing file when logs do not carry costs:
PYTHONPATH=src python3 -m agentreceipts report <runs.jsonl> --pricing pricing.json --json
# one task, a budget gate, a shareable report:
#   --task <id>   --max-cost 10 --max-task-cost 2   --format markdown -o receipts.md
```

- If calls come back **unpriced**, do not invent rates and do not fill in a
  pricing file from memory — model prices change and tiers differ. Tell the
  user which models are missing (the flag names them), offer
  `agentreceipts pricing-template`, and ask them for the rates from their
  provider page or contract. Until then, every total is a floor: say so.
- Logged costs win by default; use `--prefer-pricing` only when the user
  wants everything re-priced (e.g. modelling a provider switch), and say
  that is what you did.
- Tune `--loop-threshold` / `--retry-threshold` to the workload instead of
  dismissing flags wholesale: a research agent legitimately searches a lot.
- `--explain` (bring-your-own-key) and `--ollama` exist, but you are already
  the model reading the JSON — brief the user yourself rather than spending
  their key, unless they ask for the built-in explanation.

## Briefing the user

- Lead with the bill, the date range, and the one task that ate it
  (`most_expensive_tasks`, share of bill, tokens, calls). Agent bills are
  usually one task and a long tail.
- Then the flags with their evidence: loop counts and back-to-back stretch,
  retries plus error samples, paid-and-failed tasks, unpriced calls. Name
  the innocent explanation where one exists, and give the concrete check
  (exit condition, max-steps cap, backoff, context growth per step).
- Use the roll-ups for the second question they will ask: by model (is the
  expensive model doing cheap work?), by day (when did it change?), by tool
  (what is being called to death?). Tools have calls, not dollars — do not
  attribute LLM cost to tools.
- Distinguish active time from wall clock, cached from fresh input, and a
  floor from a bill. Never promise savings; estimate from these logs and
  label it an estimate.
- If they want this to stop happening, offer the budget gate
  (`--max-cost` / `--max-task-cost`, exit 2) in their scheduled job or CI.

## Hard limits

- Logs may contain prompts, client names and costs: keep them local, do not
  paste raw log lines into external services, and do not commit them.
- No provider keys are needed for the core — never ask for one to read logs.
- Never present the example pricing file's numbers as real prices; they are
  invented placeholders for fictional models.
