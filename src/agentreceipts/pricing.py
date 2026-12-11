"""Pricing: your table, your responsibility.

agentreceipts ships **no built-in provider prices**. Model prices change,
differ by region, tier, contract and batch/cache mode, and a stale table
baked into a CLI produces confident-looking wrong money. So:

1. If a log line already carries a cost (``cost_usd`` etc.), that wins
   by default — whoever logged it knew their contract.
2. Otherwise the line is priced from a JSON file **you** maintain
   (``--pricing pricing.json``; ``agentreceipts pricing-template`` prints
   a starting point with placeholder numbers you must replace).
3. Lines with tokens but no logged cost and no table entry are reported
   as *unpriced*, loudly, and excluded from money totals — never guessed.
"""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass
from pathlib import Path

from .models import Event


class PricingError(ValueError):
    pass


@dataclass
class ModelPrice:
    """All rates normalised to per-1M-tokens."""

    input: float
    output: float
    cached_input: float | None = None
    cache_write: float | None = None


@dataclass
class PricingTable:
    models: dict[str, ModelPrice]
    currency: str = "USD"
    warning: str = ""

    def lookup(self, model: str) -> ModelPrice | None:
        if not model:
            return self.models.get("_default")
        if model in self.models:
            return self.models[model]
        lowered = {k.lower(): v for k, v in self.models.items()}
        if model.lower() in lowered:
            return lowered[model.lower()]
        # Wildcards ("example-large*"): longest pattern wins, so a specific
        # entry beats a family-wide one.
        matches = [(len(p), price) for p, price in self.models.items()
                   if any(c in p for c in "*?[")
                   and fnmatch.fnmatchcase(model.lower(), p.lower())]
        if matches:
            return max(matches, key=lambda m: m[0])[1]
        return self.models.get("_default")


_INPUT_KEYS = ("input", "input_per_1m", "prompt", "prompt_per_1m", "in", "input_price")
_OUTPUT_KEYS = ("output", "output_per_1m", "completion", "completion_per_1m",
                "out", "output_price")
_CACHED_KEYS = ("cached_input", "cached", "cache_read", "cached_per_1m",
                "cache_read_per_1m")
_WRITE_KEYS = ("cache_write", "cache_creation", "cache_write_per_1m")


def _pick(d: dict, keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if isinstance(d.get(key), (int, float)) and not isinstance(d.get(key), bool):
            return float(d[key])
    return None


def parse_pricing(obj: dict, source: str = "pricing") -> PricingTable:
    if not isinstance(obj, dict):
        raise PricingError(f"{source}: expected a JSON object")
    unit = str(obj.get("unit", "per_1m_tokens")).lower().replace(" ", "_")
    if unit in ("per_1m_tokens", "per_million_tokens", "per_1m", "1m"):
        factor = 1.0
    elif unit in ("per_1k_tokens", "per_thousand_tokens", "per_1k", "1k"):
        factor = 1000.0
    else:
        raise PricingError(f"{source}: unknown unit {unit!r} "
                           "(use per_1m_tokens or per_1k_tokens)")
    raw_models = obj.get("models", obj)
    if not isinstance(raw_models, dict):
        raise PricingError(f"{source}: 'models' must be an object")
    models: dict[str, ModelPrice] = {}
    for name, spec in raw_models.items():
        if name.startswith("_") and name != "_default":
            continue
        if name in ("currency", "unit", "models", "warning", "note", "notes"):
            continue
        if not isinstance(spec, dict):
            raise PricingError(f"{source}: model {name!r} must map to an object "
                               'like {"input": 1.0, "output": 4.0}')
        inp, out = _pick(spec, _INPUT_KEYS), _pick(spec, _OUTPUT_KEYS)
        if inp is None or out is None:
            raise PricingError(f"{source}: model {name!r} needs both 'input' "
                               f"and 'output' rates (got {sorted(spec)})")
        cached, write = _pick(spec, _CACHED_KEYS), _pick(spec, _WRITE_KEYS)
        models[name] = ModelPrice(
            input=inp * factor, output=out * factor,
            cached_input=cached * factor if cached is not None else None,
            cache_write=write * factor if write is not None else None)
    if not models:
        raise PricingError(f"{source}: no models found")
    return PricingTable(models=models,
                        currency=str(obj.get("currency", "USD")),
                        warning=str(obj.get("_warning", obj.get("warning", ""))))


def load_pricing(path: str | Path) -> PricingTable:
    p = Path(path)
    if not p.exists():
        raise PricingError(f"pricing file not found: {path} "
                           "(run `agentreceipts pricing-template` to make one)")
    try:
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise PricingError(f"{p.name}: invalid JSON ({exc.msg} at line {exc.lineno})") from exc
    return parse_pricing(obj, p.name)


def price_event(ev: Event, table: PricingTable | None,
                prefer_pricing: bool = False) -> Event:
    """Set ``ev.cost`` / ``ev.cost_source`` in place."""
    priced: float | None = None
    if table is not None and ev.has_tokens and not ev.total_only_tokens:
        rate = table.lookup(ev.model)
        if rate is not None:
            fresh_input = ev.input_tokens - (ev.cached_tokens if ev.cached_included else 0)
            fresh_input = max(0, fresh_input)
            cached_rate = rate.cached_input if rate.cached_input is not None else rate.input
            write_rate = rate.cache_write if rate.cache_write is not None else rate.input
            priced = (fresh_input * rate.input
                      + ev.cached_tokens * cached_rate
                      + ev.cache_write_tokens * write_rate
                      + ev.output_tokens * rate.output) / 1_000_000
    if prefer_pricing and priced is not None:
        ev.cost, ev.cost_source = priced, "priced"
    elif ev.logged_cost is not None:
        ev.cost, ev.cost_source = ev.logged_cost, "logged"
    elif priced is not None:
        ev.cost, ev.cost_source = priced, "priced"
    elif ev.has_tokens:
        ev.cost, ev.cost_source = None, "unpriced"
    else:
        ev.cost, ev.cost_source = None, "none"  # tool/system line, no tokens
    return ev


def apply_pricing(events: list[Event], table: PricingTable | None,
                  prefer_pricing: bool = False) -> list[Event]:
    for ev in events:
        price_event(ev, table, prefer_pricing=prefer_pricing)
    return events


PRICING_TEMPLATE = {
    "_warning": ("EXAMPLE PLACEHOLDERS ONLY. These model names are fictional "
                 "and these numbers are invented round numbers - they are NOT "
                 "current prices for any real provider. Replace every entry "
                 "with the models you actually run and the rates from your "
                 "provider's pricing page or your contract, and re-check "
                 "them when prices change. agentreceipts cannot know what "
                 "you are billed."),
    "currency": "USD",
    "unit": "per_1m_tokens",
    "models": {
        "example-large-1": {"input": 3.0, "output": 15.0,
                            "cached_input": 0.3, "cache_write": 3.75},
        "example-small-1": {"input": 0.2, "output": 0.8, "cached_input": 0.02},
        "example-reasoning-1": {"input": 2.0, "output": 8.0, "cached_input": 0.2},
        "your-model-name-here*": {"input": 0.0, "output": 0.0},
    },
}
