"""Core data types for agentreceipts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Event:
    """One log line, normalised: an LLM call, a tool call, or both.

    Token accounting, because providers disagree:

    - ``input_tokens`` is what the log reported. For OpenAI-style logs
      (``prompt_tokens``) cached tokens are a *subset* of it; for
      Anthropic-style logs (``input_tokens`` + ``cache_read_input_tokens``)
      cache reads and cache writes are reported *separately*.
    - ``cached_included`` records which of those two worlds the line came
      from, so totals and pricing never double-count or drop cache reads.
    - ``total_only_tokens`` holds lines that reported only a total, with no
      input/output split. They count toward token totals but cannot be
      priced from a table (any split would be a guess).
    """

    source: str
    line: int
    task_id: str = "(no task id)"
    task_name: str = ""
    timestamp: datetime | None = None
    model: str = ""
    provider: str = ""
    event_type: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cached_included: bool = True
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    total_only_tokens: int = 0
    tools: list[str] = field(default_factory=list)
    duration_s: float | None = None
    error: str = ""
    retries: int = 0
    logged_cost: float | None = None
    # Filled in by pricing:
    cost: float | None = None
    cost_source: str = "none"  # logged | priced | unpriced | none

    @property
    def total_tokens(self) -> int:
        extra_cache = 0 if self.cached_included else self.cached_tokens
        return (self.input_tokens + self.output_tokens + extra_cache
                + self.cache_write_tokens + self.total_only_tokens)

    @property
    def has_tokens(self) -> bool:
        return self.total_tokens > 0

    @property
    def is_llm_call(self) -> bool:
        return self.has_tokens or bool(self.model)

    @property
    def day(self) -> str:
        return self.timestamp.date().isoformat() if self.timestamp else "(no date)"


@dataclass
class Thresholds:
    """Anomaly thresholds. Defaults are starting points, not laws."""

    loop_tool_calls: int = 10      # same tool this many times in one task
    loop_consecutive: int = 8      # ...or this many times back to back
    retry_storm: int = 5           # retries + errors in one task
    expensive_multiple: float = 3.0  # task cost vs median task cost
    expensive_share_pct: float = 40.0  # ...or this share of the whole bill


@dataclass
class IngestResult:
    events: list[Event]
    skipped: list[str] = field(default_factory=list)  # "file line N: why"
    files: list[str] = field(default_factory=list)
