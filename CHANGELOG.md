# Changelog

## 0.1.0 — 2026-12-11

First release.

- Tolerant ingestion of agent/LLM run logs: JSONL/NDJSON, JSON arrays and
  envelopes, CSV/TSV with human headers; OpenAI-style
  (`prompt_tokens`, `tool_calls[].function.name`), Anthropic-style
  (`input_tokens`, cache read/write, `tool_use` blocks) and generic flat
  shapes; nested `response`/`data`/`metadata`; ISO and epoch timestamps;
  malformed lines skipped and listed (`--strict` to fail). Cache accounting
  respects both provider styles — cached tokens as a subset of input, or
  reported separately — so nothing is double-counted or dropped.
- No built-in prices. Logged costs win by default; otherwise a user-maintained
  JSON pricing file (exact/case-insensitive/wildcard model match, cached and
  cache-write rates, per-1M or per-1k, `pricing-template` with clearly
  labelled placeholder rates). Unpriceable calls are flagged and totals are
  called a floor.
- Receipt per task (models, tokens in/out/cached, tool calls, active vs
  wall-clock time, errors with file/line, retries, cost sources), roll-ups
  by task/model/day/tool (tools carry calls, never invented dollars), most
  expensive tasks, and anomaly flags: runaway tool loops, retry storms,
  expensive tasks vs the median, paid-and-failed, unpriced calls.
- Terminal, Markdown and JSON (`--json`); `--task`, `--limit`,
  `--summary-only`, `--group-by`, `--currency`; budget gates `--max-cost`
  and `--max-task-cost` exiting 2 for CI, with an unpriced-calls warning.
- Core is free, offline, keyless, no telemetry. Optional `--explain`
  bring-your-own-key AI summary (any OpenAI-compatible endpoint via
  `AGENTRECEIPTS_LLM_*`, or a local Ollama with `--ollama`); no key means one
  quiet line and a complete report. Aggregated summary only is ever sent.
- Synthetic JSONL + CSV samples, example pricing file, and a bundled Agent
  Skill (`skills/agentreceipts/SKILL.md`).
