# agentreceipts — LLM cost tracking and AI agent audit receipts from your run logs

**Token usage, per-task agent costs, tool calls, errors and runaway loops — itemised like a receipt, from the JSONL/CSV logs you already have. Local, free, no provider keys, no observability SaaS, no telemetry.**

Agent observability platforms want an SDK in your code, an account, and your prompts on their servers before they will tell you what last night's scrape cost. Most of the time you do not need a platform. You need an answer to three questions: **what did each task cost, which one ate the bill, and was anything looping?** Your logs already know. `agentreceipts` reads them — OpenAI-style, Anthropic-style or whatever flat shape you invented at 1am — and prints a receipt per task, roll-ups by task/model/day/tool, anomaly flags with the counts behind them, and a budget gate for CI.

It ships **no built-in model prices**, on purpose. Prices change, tiers and contracts differ, and a stale table baked into a CLI produces confident-looking wrong money. Costs come from your logs when they are logged there, or from a small JSON pricing file **you** maintain. Anything it cannot price is labelled unpriced and the total is called a floor, not the bill.

## Who it is for

- **Solo builders and small teams running agents** (n8n, LangChain, CrewAI, custom loops, cron jobs) who log runs to JSONL/CSV and want to know where the API bill went without adopting a platform.
- **Automation agencies and freelancers** who need a per-task, per-client cost receipt to paste into an invoice, a report or a "why is this expensive?" thread.
- **Anyone who woke up to a bill** and suspects a tool loop, a retry storm, or context growing unbounded on every step.
- **CI / scheduled jobs** that should fail loudly when a run crosses a budget, instead of quietly costing 30x a normal day.

Not for you if you want live tracing, prompt inspection or evals — that is real observability tooling, and this deliberately is not it. This reads logs after the fact and does the money honestly.

## Quick start

Requires Python 3.11+. No dependencies, nothing to sign up for.

```bash
git clone https://github.com/Crynge/agentreceipts.git
cd agentreceipts
pip install -e .          # or skip this and use: PYTHONPATH=src python3 -m agentreceipts ...
agentreceipts report examples/agent-runs.jsonl --pricing examples/pricing.example.json
```

The bundled sample is synthetic (invented tasks, fictional `example-*` models, labelled in the file) and mixes Anthropic-style, OpenAI-style and generic flat lines, logged costs, an overnight runaway loop and a retry storm — so the quick start shows you the flags, not just a happy path.

Then your own logs:

```bash
agentreceipts pricing-template -o pricing.json   # EDIT IT: your models, your rates
agentreceipts report runs.jsonl --pricing pricing.json
agentreceipts report runs.jsonl runs.csv --pricing pricing.json --format markdown -o receipts.md
agentreceipts report runs.jsonl --pricing pricing.json --json | jq '.most_expensive_tasks'
agentreceipts report last-night.jsonl --pricing pricing.json --max-cost 5 --max-task-cost 1   # CI gate, exit 2
agentreceipts report runs.jsonl --pricing pricing.json --task competitor-scrape-009
```

If your logs already carry `cost_usd`, you can skip the pricing file entirely.

## What the output looks like

Real output from the synthetic sample above (summary and roll-ups):

```text
agentreceipts
=============
Files: agent-runs.jsonl  (40 log lines, 6 tasks)
Dates: 2026-12-08 to 2026-12-10

TOTAL  $5.3587   (median task $0.1429; cost sources: {'priced': 35, 'logged': 4, 'unpriced': 1})
Tokens 1,938,110 (in 1,769,000 · out 21,510 · cached 161,000)   LLM calls 40 · tool calls 34 · errors 7 · retries 6
  ⚠ 1 call(s) had tokens but no logged cost and no pricing-table entry — totals above are a floor, not the bill. Add the model to your pricing file (see README).

Most expensive tasks
  1. competitor-scrape-009 (Nightly competitor scrape (overnight run)) — $4.9731 (92.8% of bill, 1,711,500 tokens, 17 calls, 16 tool calls, 1 errors)
  2. research-brief-041 (Competitor pricing brief) — $0.2341 (4.4% of bill, 90,790 tokens, 6 calls, 6 tool calls, 0 errors)
  3. deploy-check-233 (Pre-deploy test check) — $0.1429 (2.7% of bill, 69,910 tokens, 7 calls, 7 tool calls, 6 errors)
  4. email-drafts-058 (Follow-up email drafts) — $0.0051 (0.1% of bill, 16,030 tokens, 4 calls, 1 tool calls, 0 errors)
  5. support-triage-117 (Morning support queue) — $0.0035 (0.1% of bill, 32,680 tokens, 5 calls, 4 tool calls, 0 errors)

Anomaly flags (6) — questions, not verdicts
  [runaway_tool_loop] competitor-scrape-009: web_fetch called 16 times in one task (16 back to back at the worst stretch) — check for a loop with no exit condition, a tool whose output the model keeps rejecting, or a missing max-steps cap
  [expensive_task] competitor-scrape-009: 92.8% of the whole bill, 34.8x the median task — the first receipt to read before optimising anything else
  [paid_and_failed] competitor-scrape-009: the task's last logged step is an error, so this spend may have bought nothing — confirm whether a later run recovered it before counting it as waste
  [retry_storm] deploy-check-233: 6 retries and 6 errors in one task — you are probably paying for the same step repeatedly; check backoff, timeouts and whether the failing call is retryable at all
  [paid_and_failed] deploy-check-233: the task's last logged step is an error, so this spend may have bought nothing — confirm whether a later run recovered it before counting it as waste
  [unpriced_calls] prototype-002: 1 token-bearing call(s) have no logged cost and no pricing-table entry (example-experimental-0), so this receipt's total is a floor, not the bill

By model
  example-large-1                   $5.2073  23 calls · in 1,640,300 · out 14,390 · cached 140,000
  example-reasoning-1               $0.1429  7 calls · in 69,400 · out 510 · cached 0
  example-small-1                   $0.0086  9 calls · in 44,300 · out 4,410 · cached 21,000
  example-experimental-0           unpriced  1 calls · in 15,000 · out 2,200 · cached 0, 1 unpriced

By day
  2026-12-08                        $0.2376  2 tasks · 11 calls · 123,470 tokens · 0 errors
  2026-12-09                        $5.1160  2 tasks · 24 calls · 1,781,410 tokens · 7 errors
  2026-12-10                        $0.0051  2 tasks · 5 calls · 33,230 tokens · 0 errors

By tool (calls only — LLM dollars are not attributed to tools)
  web_fetch                       18 calls · 2 tasks · 0 on error lines
  run_tests                        7 calls · 1 tasks · 6 on error lines
  web_search                       3 calls · 1 tasks · 0 on error lines
  lookup_customer                  2 calls · 1 tasks · 0 on error lines
  write_file                       1 calls · 1 tasks · 0 on error lines
  search_help_center               1 calls · 1 tasks · 0 on error lines
  draft_reply                      1 calls · 1 tasks · 0 on error lines
  read_crm                         1 calls · 1 tasks · 0 on error lines
```

And the receipt for the task that ate the bill:

```text
┌────────────────────────────────────────────────────────────┐
│ RECEIPT  competitor-scrape-009                             │
│ Nightly competitor scrape (overnight run)                  │
│ 2026-12-09T02:11:00  →  2026-12-09T02:45:10                │
│ ────────────────────────────────────────────────────────── │
│ example-large-1  x17                               $4.9731 │
│   in 1,600,000 · out 9,500 · cached 102,000                │
│ ────────────────────────────────────────────────────────── │
│ Tokens                                           1,711,500 │
│ LLM calls / tool calls                             17 / 16 │
│   web_fetch                                            x16 │
│ Active time / wall clock                  4m 21s / 34m 10s │
│ Errors / retries                                     1 / 0 │
│   ! context length exceeded  (agent-runs.jsonl line 30)    │
│ ────────────────────────────────────────────────────────── │
│ TOTAL                                              $4.9731 │
│ cost sources: {'priced': 17}                               │
│ ⚠ runaway_tool_loop                                        │
│ ⚠ expensive_task                                           │
│ ⚠ paid_and_failed                                          │
└────────────────────────────────────────────────────────────┘

```

## Free, and bring your own key

**The core is 100% free and offline.** Parsing, receipts, roll-ups, anomaly flags, budget gates, Markdown and JSON: MIT-licensed, standard library only, no API key, no paid service, no account, no telemetry, no network calls. That is the whole product, not a trial of it.

There is one optional extra: `--explain` asks a language model to turn the summary into plain English — where the money went, which loop looks wasteful and why, and what to cut first. It only ever runs with credentials **you** supply, to an endpoint **you** choose:

```bash
# Any OpenAI-compatible endpoint, your key:
export AGENTRECEIPTS_LLM_API_KEY=...            # or OPENAI_API_KEY
export AGENTRECEIPTS_LLM_BASE_URL=https://api.openai.com/v1   # optional; point it anywhere compatible
export AGENTRECEIPTS_LLM_MODEL=your-model       # optional
agentreceipts report runs.jsonl --pricing pricing.json --explain

# Or fully local with Ollama - no key, nothing leaves your machine:
export AGENTRECEIPTS_LLM_MODEL=llama3.1
agentreceipts report runs.jsonl --pricing pricing.json --ollama
```

No key configured? `--explain` prints one line saying it was skipped and the report is complete anyway — never an error, never a nag. Provider down? Same. When you do opt in, only the **aggregated summary** is sent (totals, roll-ups, flags, task ids): agentreceipts never stores prompts or completions in the first place, so there is no log content to leak. If task ids themselves are sensitive in your shop, use Ollama or skip it. No keys are bundled with this repo, ever, and the tests exercise the AI path with a fake transport — no real network, no real keys.

## Log formats

One event per line (`.jsonl` / `.ndjson` / `.log`), a JSON array or `{"events": [...]}` (`.json` — and a `.json` file that is secretly JSONL is detected), or CSV/TSV with a header row. Multiple files merge into one report. Malformed lines are skipped and listed (`--strict` to fail instead); `#` comment lines in JSONL are ignored. Keys match case-insensitively with spaces and punctuation folded, so a CSV header like `Prompt Tokens` works.

Recognised shapes, and the field names it looks for:

| Thing | Accepted fields (first match wins) |
|---|---|
| Task | `task_id`, `task`, `run_id`, `trace_id`, `session_id`, `job_id`, `workflow`, `conversation_id`, `thread_id`, else `task_name`/`name`, else `(no task id)` |
| Time | `timestamp`, `ts`, `time`, `created_at`, `started_at`, `start_time`, `date` — ISO 8601 with/without `Z` or offset, common date strings, epoch seconds or milliseconds |
| Model | `model`, `model_name`, `llm_model`, `engine`, `deployment`, `model_id` |
| Tokens in | `usage.prompt_tokens` (OpenAI), `usage.input_tokens` (Anthropic), `tokens_in`, `input_token_count`, … |
| Tokens out | `usage.completion_tokens`, `usage.output_tokens`, `tokens_out`, `generated_tokens`, … |
| Cached | `usage.prompt_tokens_details.cached_tokens`, `cached_tokens` (subset of input); `cache_read_input_tokens`, `cache_creation_input_tokens` (separate, Anthropic-style) |
| Total only | `total_tokens` — counted, but never priced from a table (any in/out split would be a guess) |
| Tools | `tool_calls[].function.name`, `tool_calls[].name`, Anthropic `content[]` `tool_use` blocks, `tool`, `tool_name`, `tools` (`a;b` in CSV), or a bare `tool_calls: 3` count |
| Cost | `cost_usd`, `total_cost`, `cost`, `spend`, `charge`, `usage.cost`, `"$0.0013"` strings |
| Duration | `duration_ms`, `latency_ms`, `duration_s`, `"3.2s"` / `"300ms"`, bare `duration` (seconds), or `started_at` + `ended_at` |
| Errors | `error` (string or object), `status: failed/error/timeout`, `success: false`, `status_code >= 400` |
| Retries | `retry_count`, `retries`, `is_retry`, `attempt > 1` |

Envelopes are unwrapped: payloads under `response` / `data` / `result` / `payload`, task ids under `metadata`. Unknown fields are ignored. A line with a tool but no tokens is a tool/system step, not an unpriced LLM call.

**Cache accounting is the subtle part, and it is handled explicitly.** OpenAI-style cached tokens are a *subset* of `prompt_tokens`; Anthropic-style cache reads/writes are reported *separately* from `input_tokens`. Mixing those up double-counts or drops cache traffic in both tokens and money, so each line records which world it came from.

### Pricing file (yours to maintain)

```bash
agentreceipts pricing-template -o pricing.json
```

```json
{
  "_warning": "EXAMPLE PLACEHOLDERS ONLY ... NOT current prices for any real provider ...",
  "currency": "USD",
  "unit": "per_1m_tokens",
  "models": {
    "example-large-1": { "input": 3.0, "output": 15.0, "cached_input": 0.3, "cache_write": 3.75 },
    "your-model-family*": { "input": 0.2, "output": 0.8 }
  }
}
```

> ⚠ **The shipped rates are invented round numbers for fictional models.** They exist so the sample runs. Replace every entry with the models you actually run and the rates from your provider's pricing page or your contract — and re-check them when prices, tiers or cache terms change. agentreceipts cannot know what you are billed, and it will not pretend to.

Rules: a cost already in the log wins by default (`--prefer-pricing` to re-price everything from the table, e.g. to model a provider switch); exact model match, then case-insensitive, then wildcards (`small*`, longest pattern wins), then an optional `_default`; `cached_input` and `cache_write` fall back to the input rate; `unit` may be `per_1m_tokens` or `per_1k_tokens`. Token-bearing lines with no logged cost and no table entry are **unpriced**: counted everywhere, flagged, and excluded from money rather than folded in as zero.

## Anomaly flags

Flags are questions, not verdicts — a research agent *should* search twelve times. Each carries its evidence counts so you can dismiss it in seconds.

- **`runaway_tool_loop`** — same tool ≥10 times in one task, or ≥8 back to back (`--loop-threshold`). Usually a missing exit condition, a tool whose output the model keeps rejecting, or no max-steps cap.
- **`retry_storm`** — retries + errors ≥5 in one task (`--retry-threshold`), with error samples. You are probably paying for the same step repeatedly.
- **`expensive_task`** — ≥3x the median task cost, or ≥40% of the whole bill (only with 3+ tasks; with two, one always "dominates"). Read this receipt before optimising anything else.
- **`paid_and_failed`** — the task's last logged step is an error, so the spend may have bought nothing. Confirm a later run did not recover it before calling it waste.
- **`unpriced_calls`** — tokens with no logged cost and no pricing entry, naming the models to add.

Plus **most expensive tasks** on every report (`--top N`), because agent bills are almost always one task and a long tail of rounding errors.

## How the numbers work (and what it refuses to do)

- **Tool roll-ups have no dollars.** A model call that requested three tools did not spend a third of its cost on each. Tools get calls, tasks and error lines; money stays with tasks, models and days, where it is real.
- **Active time vs wall clock are separate**: summed reported durations vs first-to-last timestamp. A task can burn 4 minutes of model time across 34 minutes of wall clock, and both facts matter.
- **Days are the log's own dates** (the offset in the timestamp is respected, not converted; epoch timestamps are UTC). Log in one timezone if day roll-ups matter to you.
- **Median, not mean**, for the typical task — one runaway should not redefine normal.
- Money prints to 4 decimals under 100, because agent tasks live in fractions of a cent and `$0.00` is not a receipt. JSON keeps 6.
- No savings promises. A flag says what happened and what to check; whether cutting it saves money depends on whether the work was worth doing, which only you know.

## CLI reference

```text
agentreceipts report FILES... [options]
agentreceipts pricing-template [-o pricing.json]
```

| Option | What it does |
|---|---|
| `--pricing FILE` | your pricing JSON; without it, only logged costs count |
| `--prefer-pricing` | price from the table even when a line has a logged cost |
| `--format terminal\|markdown\|json`, `--json` | output format (JSON is the full structure: summary, roll-ups, flags with evidence, every receipt) |
| `-o, --output FILE` | write the report to a file |
| `--currency USD` | display currency (default: the pricing file's, else USD; symbols for USD/EUR/GBP/INR/JPY, codes otherwise) |
| `--task ID` | only this task (repeatable); an unknown id lists the tasks that are in the log |
| `--summary-only` / `--limit N` / `--top N` | no receipts / at most N receipts / N most-expensive tasks |
| `--group-by task,model,day,tool` | which roll-ups to show |
| `--max-cost AMOUNT` | **budget gate**: exit 2 if the total exceeds it (report still prints) |
| `--max-task-cost AMOUNT` | exit 2 if any single task exceeds it, naming the tasks |
| `--loop-threshold N` / `--retry-threshold N` | tune the anomaly flags |
| `--strict` | fail on malformed lines instead of skipping and listing them |
| `--explain` / `--ollama` | optional bring-your-own-key AI summary (see above) |

Exit codes: `0` fine, `1` unreadable input, `2` budget gate exceeded. If unpriced calls exist, the gate warns on stderr that it saw a floor, not the bill — a green CI run should never be an accident of a missing pricing entry.

Scheduled check, in spirit:

```bash
agentreceipts report /var/log/agents/$(date +%F).jsonl --pricing pricing.json \
  --max-cost 10 --max-task-cost 2 --format markdown -o receipts-$(date +%F).md
```

## Agent Skill included

`skills/agentreceipts/SKILL.md` teaches a coding/agent assistant to run this CLI on your logs and brief you from the JSON — leading with the bill and the loop, never inventing prices, never calling a floor a total. Point your agent at it, or copy it into your skills directory.

## FAQ

**Why no built-in prices for the big models?** Because they would be wrong within months, and wrong in the dangerous direction: precise-looking. Rates vary by tier, region, batch mode, cache terms and contract. A ten-line file you own beats a table I would have to maintain for providers I do not work for. `pricing-template` gets you started; your provider's pricing page finishes it.

**My framework logs a different shape. Will it work?** Probably — the field table above is wide, envelopes are unwrapped, and unknown fields are ignored. Run it and check the unpriced/task counts. If a shape misses, open an issue with two or three *invented* lines in that shape (never real logs with prompts in them) and it can be added.

**Does it send my logs anywhere?** No. The core has no network code path at all. The optional `--explain` sends only the aggregated summary, only to the endpoint you configured, only when you ask — and `--ollama` keeps even that local. Prompts and completions are never read into the report.

**The total does not match my provider bill. Why?** Usually one of: unpriced calls (it tells you), a pricing file that does not match your tier/cache terms, calls your code never logged, batch or fine-tuning charges that are not per-token run logs, or taxes/credits. Treat the provider bill as truth and this as the per-task explanation of it; a persistent gap is itself a finding — something is running unlogged.

**Can I use it for client billing?** As the itemisation behind an invoice, yes — Markdown receipts per task, cost sources stated. Verify your pricing file against your actual bill first, and decide your markup yourself; the tool reports cost, not price.

**What about costs that are not tokens** (search APIs, browser sessions, vector DBs)? Log them as lines with `task_id`, `tool` and `cost_usd` and they land on the right receipt. First-class non-token line items are on the roadmap.

**Huge logs?** It reads files into memory and is built for run logs, not a data warehouse. Daily files and `--summary-only` go a long way; streaming is on the roadmap if real logs demand it.

## Roadmap

- Log shapes from the wild: more framework/export formats, as people send invented samples
- Non-token line items (search/browser/DB charges) as first-class receipt rows
- `--since` / `--until` and task-name pattern filters; compare two periods ("what changed this week?")
- Per-task budget file (different caps for the scrape and the support bot) and a GitHub Actions example
- Streaming ingestion for very large JSONL
- HTML receipt export for client reports

Deliberately not on it: bundled provider prices, hosted dashboards, SDKs, telemetry, or auto-applying "fixes" to your agents.

## Development

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Python 3.11+, standard library only, no dev dependencies. Tests cover the log shapes, cache accounting in both provider styles, pricing precedence and wildcards, every anomaly flag, roll-up reconciliation, budget-gate exit codes, and the optional AI layer with a fake transport (no network, no keys).

## License

MIT — see [LICENSE](LICENSE). Built by Sameer Alam, who runs enough agent pipelines to have met the overnight loop personally.
