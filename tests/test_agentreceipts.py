"""Stdlib unittest suite. No network, no keys: the AI tests use a fake transport."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentreceipts import cli  # noqa: E402
from agentreceipts.ai import compact_summary, explain  # noqa: E402
from agentreceipts.analysis import (build_receipts, flag_anomalies,  # noqa: E402
                                    rollup, summarise, tool_rollup)
from agentreceipts.ingest import (IngestError, event_from_dict,  # noqa: E402
                                  load_file, parse_timestamp)
from agentreceipts.models import Thresholds  # noqa: E402
from agentreceipts.pricing import (PricingError, apply_pricing,  # noqa: E402
                                   parse_pricing, price_event)
from agentreceipts.report import money, render_json, render_markdown, render_terminal  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
TABLE = parse_pricing({
    "currency": "USD", "unit": "per_1m_tokens",
    "models": {"big": {"input": 3.0, "output": 15.0, "cached_input": 0.3,
                       "cache_write": 3.75},
               "small*": {"input": 0.2, "output": 0.8}}})


def ev(d, line=1):
    return event_from_dict(d, "t.jsonl", line)


def run_cli(argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env or {}, clear=False):
        for key in ("AGENTRECEIPTS_LLM_API_KEY", "OPENAI_API_KEY",
                    "AGENTRECEIPTS_LLM_PROVIDER"):
            if not (env and key in env):
                os.environ.pop(key, None)
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class TestIngestShapes(unittest.TestCase):
    def test_openai_style_cached_is_subset(self):
        e = ev({"task_id": "a", "model": "big",
                "usage": {"prompt_tokens": 10000, "completion_tokens": 500,
                          "prompt_tokens_details": {"cached_tokens": 8000}},
                "tool_calls": [{"function": {"name": "search"}}]})
        self.assertEqual((e.input_tokens, e.output_tokens, e.cached_tokens),
                         (10000, 500, 8000))
        self.assertTrue(e.cached_included)
        self.assertEqual(e.total_tokens, 10500)  # cache NOT double-counted
        self.assertEqual(e.tools, ["search"])

    def test_anthropic_style_cache_separate_and_tool_use(self):
        e = ev({"task_id": "a", "model": "big",
                "usage": {"input_tokens": 2000, "output_tokens": 500,
                          "cache_read_input_tokens": 8000,
                          "cache_creation_input_tokens": 1000},
                "content": [{"type": "text"}, {"type": "tool_use", "name": "fetch"}]})
        self.assertFalse(e.cached_included)
        self.assertEqual(e.total_tokens, 11500)
        self.assertEqual(e.tools, ["fetch"])

    def test_generic_flat_with_logged_cost(self):
        e = ev({"run_id": "r1", "tokens_in": "3,200", "tokens_out": 840,
                "cost_usd": "$0.001312", "tool": "read_crm", "duration": "3.2s"})
        self.assertEqual(e.task_id, "r1")
        self.assertEqual(e.input_tokens, 3200)
        self.assertAlmostEqual(e.logged_cost, 0.001312)
        self.assertEqual(e.duration_s, 3.2)

    def test_nested_response_and_metadata_task(self):
        e = ev({"metadata": {"task_id": "t9"},
                "response": {"model": "big",
                             "usage": {"prompt_tokens": 100, "completion_tokens": 10}}})
        self.assertEqual((e.task_id, e.model, e.input_tokens), ("t9", "big", 100))

    def test_top_level_wins_over_nested(self):
        e = ev({"task_id": "outer", "model": "big",
                "response": {"model": "other", "usage": {"input_tokens": 5}}})
        self.assertEqual(e.model, "big")

    def test_total_only_tokens_not_split(self):
        e = ev({"task_id": "a", "model": "big", "usage": {"total_tokens": 9000}})
        self.assertEqual(e.total_only_tokens, 9000)
        price_event(e, TABLE)
        self.assertEqual(e.cost_source, "unpriced")  # a split would be a guess

    def test_errors_from_status_success_and_http(self):
        self.assertTrue(ev({"status": "failed"}).error)
        self.assertTrue(ev({"success": False}).error)
        self.assertEqual(ev({"status_code": 429}).error, "HTTP 429")
        self.assertEqual(ev({"error": {"message": "boom"}}).error, "boom")
        self.assertEqual(ev({"status": "ok", "error": None}).error, "")

    def test_retries_explicit_attempt_and_flag(self):
        self.assertEqual(ev({"retry_count": 3}).retries, 3)
        self.assertEqual(ev({"attempt": 4}).retries, 1)
        self.assertEqual(ev({"attempt": 1}).retries, 0)
        self.assertEqual(ev({"is_retry": True}).retries, 1)

    def test_tool_count_int_and_semicolon_list(self):
        self.assertEqual(len(ev({"tool_calls": 3}).tools), 3)
        self.assertEqual(ev({"tool": "a;b"}).tools, ["a", "b"])
        self.assertEqual(ev({"tools": "x|y"}).tools, ["x", "y"])

    def test_durations_ms_string_and_start_end(self):
        self.assertEqual(ev({"duration_ms": 1500}).duration_s, 1.5)
        self.assertEqual(ev({"duration": "300ms"}).duration_s, 0.3)
        e = ev({"timestamp": "2026-12-08T09:00:00Z", "ended_at": "2026-12-08T09:01:30Z"})
        self.assertEqual(e.duration_s, 90.0)

    def test_timestamps_iso_epoch_s_and_ms(self):
        self.assertEqual(parse_timestamp("2026-12-08T09:00:00Z").year, 2026)
        self.assertEqual(parse_timestamp(1765000000).year, 2025)
        self.assertEqual(parse_timestamp(1765000000000).year, 2025)
        self.assertIsNone(parse_timestamp("not a date"))
        self.assertIsNone(parse_timestamp(42))

    def test_no_task_id_bucket_and_name_fallback(self):
        self.assertEqual(ev({"model": "big"}).task_id, "(no task id)")
        self.assertEqual(ev({"task_name": "Nightly job"}).task_id, "Nightly job")


class TestFiles(unittest.TestCase):
    def _write(self, name, text):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name) / name
        p.write_text(text)
        return p

    def test_jsonl_skips_malformed_and_comments(self):
        p = self._write("a.jsonl", '# comment\n{"task_id":"a","model":"big",'
                        '"usage":{"input_tokens":10}}\nnot json\n\n'
                        '{"task_id":"a","model":"big","usage":{"input_tokens":20}}\n')
        events, skipped = load_file(p)
        self.assertEqual(len(events), 2)
        self.assertEqual(len(skipped), 1)
        self.assertIn("line 3", skipped[0])

    def test_strict_raises(self):
        p = self._write("a.jsonl", '{"task_id":"a"}\noops\n')
        with self.assertRaises(IngestError):
            load_file(p, strict=True)

    def test_json_array_and_wrapped_and_jsonl_in_json(self):
        arr = self._write("a.json", json.dumps([{"task_id": "a"}, {"task_id": "b"}]))
        self.assertEqual(len(load_file(arr)[0]), 2)
        wrapped = self._write("b.json", json.dumps({"events": [{"task_id": "a"}]}))
        self.assertEqual(len(load_file(wrapped)[0]), 1)
        misnamed = self._write("c.json", '{"task_id":"a"}\n{"task_id":"b"}\n')
        self.assertEqual(len(load_file(misnamed)[0]), 2)

    def test_csv_human_headers_and_semicolons(self):
        p = self._write("a.csv", "Task ID;Model;Input Tokens;Output Tokens;Tool\n"
                        "a;big;1000;100;search\n")
        events, _ = load_file(p)
        self.assertEqual((events[0].task_id, events[0].input_tokens,
                          events[0].tools), ("a", 1000, ["search"]))

    def test_csv_unknown_headers_error_lists_them(self):
        p = self._write("a.csv", "foo,bar\n1,2\n")
        with self.assertRaises(IngestError) as ctx:
            load_file(p)
        self.assertIn("foo", str(ctx.exception))

    def test_missing_file(self):
        with self.assertRaises(IngestError):
            load_file("/nonexistent/nope.jsonl")


class TestPricing(unittest.TestCase):
    def test_logged_cost_wins_by_default(self):
        e = ev({"model": "big", "cost_usd": 9.99,
                "usage": {"input_tokens": 1000, "output_tokens": 100}})
        price_event(e, TABLE)
        self.assertEqual((e.cost, e.cost_source), (9.99, "logged"))

    def test_prefer_pricing_overrides_logged(self):
        e = ev({"model": "big", "cost_usd": 9.99,
                "usage": {"input_tokens": 1_000_000, "output_tokens": 0}})
        price_event(e, TABLE, prefer_pricing=True)
        self.assertAlmostEqual(e.cost, 3.0)

    def test_cached_subset_priced_at_cached_rate(self):
        e = ev({"model": "big", "usage": {
            "prompt_tokens": 1_000_000, "completion_tokens": 0,
            "prompt_tokens_details": {"cached_tokens": 800_000}}})
        price_event(e, TABLE)
        self.assertAlmostEqual(e.cost, 0.2 * 3.0 + 0.8 * 0.3)

    def test_anthropic_cache_read_and_write_rates(self):
        e = ev({"model": "big", "usage": {
            "input_tokens": 1_000_000, "output_tokens": 1_000_000,
            "cache_read_input_tokens": 1_000_000,
            "cache_creation_input_tokens": 1_000_000}})
        price_event(e, TABLE)
        self.assertAlmostEqual(e.cost, 3.0 + 15.0 + 0.3 + 3.75)

    def test_wildcard_case_insensitive_and_unpriced(self):
        e = ev({"model": "SMALL-2026-01", "usage": {"input_tokens": 1_000_000}})
        price_event(e, TABLE)
        self.assertAlmostEqual(e.cost, 0.2)
        unknown = ev({"model": "mystery", "usage": {"input_tokens": 5000}})
        price_event(unknown, TABLE)
        self.assertEqual((unknown.cost, unknown.cost_source), (None, "unpriced"))

    def test_no_table_counts_logged_only(self):
        priced = ev({"model": "big", "usage": {"input_tokens": 5000}})
        logged = ev({"model": "big", "cost_usd": 1.5, "usage": {"input_tokens": 5}})
        tool_only = ev({"task_id": "a", "tool": "fetch"})
        apply_pricing([priced, logged, tool_only], None)
        self.assertEqual(priced.cost_source, "unpriced")
        self.assertEqual(logged.cost, 1.5)
        self.assertEqual(tool_only.cost_source, "none")

    def test_per_1k_unit_and_bad_tables(self):
        t = parse_pricing({"unit": "per_1k_tokens",
                           "models": {"m": {"input": 0.003, "output": 0.015}}})
        self.assertAlmostEqual(t.models["m"].input, 3.0)
        with self.assertRaises(PricingError):
            parse_pricing({"models": {"m": {"input": 1}}})
        with self.assertRaises(PricingError):
            parse_pricing({"unit": "per_token-ish",
                           "models": {"m": {"input": 1, "output": 2}}})


def sample_events():
    raw = []
    for i in range(12):  # runaway loop, expensive
        raw.append({"task_id": "loop", "model": "big",
                    "timestamp": f"2026-12-09T02:{i:02d}:00Z",
                    "usage": {"input_tokens": 100_000, "output_tokens": 400},
                    "tool_calls": [{"name": "web_fetch"}], "duration_ms": 5000})
    for i in range(6):  # retry storm ending in failure
        raw.append({"task_id": "flaky", "model": "big",
                    "timestamp": f"2026-12-09T14:2{i}:00Z", "attempt": i + 1,
                    "usage": {"input_tokens": 9000, "output_tokens": 50},
                    "error": "HTTP 429", "tool": "run_tests"})
    for name in ("ok-1", "ok-2", "ok-3"):
        raw.append({"task_id": name, "model": "small-1",
                    "timestamp": "2026-12-08T09:00:00Z",
                    "usage": {"input_tokens": 4000, "output_tokens": 400},
                    "tool": "search", "duration_ms": 2000})
    events = [ev(d, i + 1) for i, d in enumerate(raw)]
    return apply_pricing(events, TABLE)


class TestAnalysis(unittest.TestCase):
    def setUp(self):
        self.events = sample_events()
        self.receipts = build_receipts(self.events)
        self.flags = flag_anomalies(self.receipts)
        self.summary = summarise(self.events, self.receipts, self.flags,
                                 ["t.jsonl"], [])

    def test_receipts_sorted_by_cost_with_detail(self):
        top = self.receipts[0]
        self.assertEqual(top.task_id, "loop")
        self.assertEqual(top.tool_counts["web_fetch"], 12)
        self.assertEqual(top.llm_calls, 12)
        self.assertEqual(top.active_s, 60.0)
        self.assertGreater(top.wall_clock_s, 0)

    def test_anomaly_flags_all_kinds(self):
        kinds = {(f["type"], f["task_id"]) for f in self.flags}
        self.assertIn(("runaway_tool_loop", "loop"), kinds)
        self.assertIn(("expensive_task", "loop"), kinds)
        self.assertIn(("retry_storm", "flaky"), kinds)
        self.assertIn(("paid_and_failed", "flaky"), kinds)
        loop = next(f for f in self.flags if f["type"] == "runaway_tool_loop")
        self.assertEqual(loop["evidence"]["max_consecutive"], 12)

    def test_thresholds_can_silence_flags(self):
        receipts = build_receipts(self.events)
        flags = flag_anomalies(receipts, Thresholds(
            loop_tool_calls=99, loop_consecutive=99, retry_storm=99,
            expensive_multiple=99999, expensive_share_pct=101))
        self.assertEqual({f["type"] for f in flags}, {"paid_and_failed"})

    def test_rollups_reconcile_with_total(self):
        total = self.summary["total_cost"]
        self.assertAlmostEqual(sum(r["cost"] for r in self.summary["by_model"]),
                               total, places=5)
        self.assertAlmostEqual(sum(r["cost"] for r in self.summary["by_day"]),
                               total, places=5)
        self.assertAlmostEqual(sum(r["cost"] for r in self.summary["by_task"]),
                               total, places=5)
        self.assertEqual([r["day"] for r in self.summary["by_day"]],
                         ["2026-12-08", "2026-12-09"])

    def test_tool_rollup_has_no_dollars(self):
        rows = tool_rollup(self.events)
        self.assertEqual(rows[0]["tool"], "web_fetch")
        self.assertNotIn("cost", rows[0])

    def test_most_expensive_and_unpriced_flag(self):
        self.assertEqual(self.summary["most_expensive_tasks"][0]["task_id"], "loop")
        events = apply_pricing([ev({"task_id": "x", "model": "mystery",
                                    "usage": {"input_tokens": 100}})], TABLE)
        flags = flag_anomalies(build_receipts(events))
        self.assertEqual(flags[0]["type"], "unpriced_calls")

    def test_renderers(self):
        terminal = render_terminal(self.summary)
        self.assertIn("RECEIPT  loop", terminal)
        self.assertIn("runaway_tool_loop", terminal)
        md = render_markdown(self.summary)
        self.assertIn("## By model", md)
        self.assertIn("verify rates", md)
        data = json.loads(render_json(self.summary))
        self.assertEqual(data["tasks"], 5)
        self.assertEqual(money(0.001312), "$0.0013")
        self.assertEqual(money(1234.5, "AED"), "AED 1,234.50")


class TestCLI(unittest.TestCase):
    def test_sample_quick_start(self):
        code, out, _ = run_cli(["report", str(EXAMPLES / "agent-runs.jsonl"),
                                "--pricing", str(EXAMPLES / "pricing.example.json")])
        self.assertEqual(code, 0)
        self.assertIn("competitor-scrape-009", out)
        self.assertIn("RECEIPT", out)

    def test_budget_gates_exit_2_but_still_print(self):
        code, out, err = run_cli(["report", str(EXAMPLES / "agent-runs.jsonl"),
                                  "--pricing", str(EXAMPLES / "pricing.example.json"),
                                  "--max-cost", "2", "--summary-only"])
        self.assertEqual(code, 2)
        self.assertIn("TOTAL", out)
        self.assertIn("BUDGET EXCEEDED", err)
        code, _, err = run_cli(["report", str(EXAMPLES / "agent-runs.jsonl"),
                                "--pricing", str(EXAMPLES / "pricing.example.json"),
                                "--max-task-cost", "1", "--summary-only"])
        self.assertEqual(code, 2)
        self.assertIn("competitor-scrape-009", err)
        code, _, _ = run_cli(["report", str(EXAMPLES / "agent-runs.jsonl"),
                              "--pricing", str(EXAMPLES / "pricing.example.json"),
                              "--max-cost", "999", "--summary-only"])
        self.assertEqual(code, 0)

    def test_json_flag_task_filter_and_bad_task(self):
        code, out, _ = run_cli(["report", str(EXAMPLES / "agent-runs.csv"),
                                "--pricing", str(EXAMPLES / "pricing.example.json"),
                                "--json", "--task", "weekly-report-077"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["tasks"], 1)
        code, _, err = run_cli(["report", str(EXAMPLES / "agent-runs.csv"),
                                "--task", "nope"])
        self.assertEqual(code, 1)
        self.assertIn("weekly-report-077", err)  # tells you what IS there

    def test_pricing_template_is_labelled_placeholder(self):
        code, out, _ = run_cli(["pricing-template"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertIn("NOT", data["_warning"])
        self.assertIn("fictional", data["_warning"])

    def test_no_pricing_file_still_works_on_logged_costs(self):
        code, out, _ = run_cli(["report", str(EXAMPLES / "agent-runs.jsonl"),
                                "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertGreater(data["total_cost"], 0)      # the logged-cost task
        self.assertGreater(data["unpriced_calls"], 0)  # and it says so


class TestOptionalAI(unittest.TestCase):
    SUMMARY = {"currency": "USD", "total_cost": 5.36, "tasks": 6,
               "unpriced_calls": 1, "most_expensive_tasks": [],
               "anomalies": [], "receipts": [{"task_id": "secret-detail"}],
               "files": ["x.jsonl"]}

    def test_no_key_skips_quietly_and_core_is_complete(self):
        text, note = explain(self.SUMMARY, env={})
        self.assertIsNone(text)
        self.assertIn("skipped", note)
        code, out, err = run_cli(["report", str(EXAMPLES / "agent-runs.jsonl"),
                                  "--pricing", str(EXAMPLES / "pricing.example.json"),
                                  "--summary-only", "--explain"])
        self.assertEqual(code, 0)                 # never an error
        self.assertIn("TOTAL", out)               # full report anyway
        self.assertEqual(err.count("skipped"), 1)  # one line, no nagging

    def test_byok_openai_compatible_fake_transport(self):
        seen = {}

        def fake(url, payload, headers, timeout):
            seen.update(url=url, payload=payload, headers=headers)
            return {"choices": [{"message": {"content": "The scrape ate it."}}]}

        text, note = explain(self.SUMMARY, transport=fake, env={
            "AGENTRECEIPTS_LLM_API_KEY": "test-key-not-real",
            "AGENTRECEIPTS_LLM_BASE_URL": "https://example.invalid/v1",
            "AGENTRECEIPTS_LLM_MODEL": "some-model"})
        self.assertEqual(text, "The scrape ate it.")
        self.assertEqual(seen["url"], "https://example.invalid/v1/chat/completions")
        self.assertEqual(seen["headers"]["Authorization"], "Bearer test-key-not-real")
        self.assertEqual(seen["payload"]["model"], "some-model")
        sent = seen["payload"]["messages"][1]["content"]
        self.assertIn("5.36", sent)
        self.assertNotIn("secret-detail", sent)  # aggregates only, no receipts

    def test_openai_key_fallback(self):
        def fake(url, payload, headers, timeout):
            self.assertEqual(headers["Authorization"], "Bearer fallback-key")
            return {"choices": [{"message": {"content": "ok"}}]}
        text, _ = explain(self.SUMMARY, transport=fake,
                          env={"OPENAI_API_KEY": "fallback-key"})
        self.assertEqual(text, "ok")

    def test_ollama_local_no_key(self):
        def fake(url, payload, headers, timeout):
            self.assertEqual(url, "http://localhost:11434/api/chat")
            self.assertEqual(headers, {})  # no key leaves the machine
            self.assertFalse(payload["stream"])
            return {"message": {"content": "Local answer."}}
        text, note = explain(self.SUMMARY, transport=fake, env={}, ollama=True)
        self.assertEqual(text, "Local answer.")
        self.assertIn("Ollama", note)

    def test_provider_failure_never_raises(self):
        def boom(url, payload, headers, timeout):
            raise ConnectionError("down")
        text, note = explain(self.SUMMARY, transport=boom,
                             env={"AGENTRECEIPTS_LLM_API_KEY": "x"})
        self.assertIsNone(text)
        self.assertIn("complete without it", note)

    def test_compact_summary_excludes_receipts_and_files(self):
        compact = compact_summary(self.SUMMARY)
        self.assertNotIn("receipts", compact)
        self.assertNotIn("files", compact)


if __name__ == "__main__":
    unittest.main()
