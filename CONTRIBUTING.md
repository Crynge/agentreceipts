# Contributing

Thanks for looking. agentreceipts is deliberately small: Python 3.11+,
standard library only, core fully offline with no keys and no telemetry.
PRs that keep it that way are very welcome.

## Setup

```bash
git clone https://github.com/Crynge/agentreceipts.git
cd agentreceipts
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

No install step, no dev dependencies, no API keys — the AI tests use a
fake transport.

## Especially welcome

- **Log shapes from the wild** — n8n, LangChain, CrewAI, AutoGen, provider
  usage exports, gateway logs. Send two or three *invented* lines in the
  shape; never real logs, which tend to contain prompts and client names.
- **New anomaly flags**, if each carries its evidence counts, names the
  innocent explanation, and comes with a test.
- Threshold feedback from real agent workloads.

## Ground rules

- **No built-in provider prices.** Not even "just the popular ones, updated
  recently". The pricing file is the user's; examples stay fictional models
  with invented numbers, labelled as such.
- Language stays honest: unpriced means the total is a floor, flags are
  questions, and nothing promises savings.
- The core never touches a network. AI stays optional, bring-your-own-key
  or local, and must degrade to one quiet line — never an error or a nag.
- Every parsing change needs an edge-case test; money paths need a test that
  would catch double-counting cached tokens.
