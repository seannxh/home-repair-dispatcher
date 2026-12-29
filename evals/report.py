"""Turns raw result rows into the score sheet."""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from pathlib import Path

import yaml

from .graders import CRITICAL

PRICES = yaml.safe_load((Path(__file__).parent / "model_prices.yaml").read_text())


def cost(model: str | None, usage: dict) -> float | None:
    rate = PRICES.get(model or "")
    if not rate:
        return None
    return (
        usage["input_tokens"] * rate["input"]
        + usage["output_tokens"] * rate["output"]
        + usage["cache_read_tokens"] * rate["cache_read"]
        + usage["cache_write_tokens"] * rate["cache_write"]
    ) / 1_000_000


def interval(passed: int, total: int) -> tuple[int, int]:
    """95% Wilson interval, in percent: how far luck alone could move the score."""
    if not total:
        return 0, 100
    z, p = 1.96, passed / total
    mid = (p + z * z / (2 * total)) / (1 + z * z / total)
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return round(100 * (mid - half)), round(100 * (mid + half))


def _line(name: str, passed: int, total: int) -> str:
    low, high = interval(passed, total)
    pct = f"{100 * passed / total:.0f}%" if total else "n/a"
    return f"| {name} | {passed}/{total} | {pct} | {low} to {high}% |"


def build(rows: list[dict], errors: list[dict], split: str, agent: str, judge: dict | None = None) -> str:
    out = []
    if agent != "claude":
        out += [f"**SELF-TEST with the fake agent `{agent}`. This checks the scorer. It is not a score for the real agent.**", ""]
    models = sorted({r["model"] for r in rows if r["model"]})
    out += [f"# Score sheet: {split} set", "", f"Agent: {agent}. Model: {', '.join(models) or 'none'}.", ""]
    if errors:
        out += [f"**{len(errors)} attempts gave no answer (they broke or hit the token cap) and are left out of the score** (see errors.jsonl).", ""]

    by_cat, by_check = defaultdict(list), defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r["passed"])
        for name, ok in r["checks"].items():
            by_check[name].append(ok)
    head = "| | Passed | Score | Luck could make it |\n|---|---|---|---|"
    out += ["A case passes only if every check on it passes.", "", head]
    out += [_line(c, sum(v), len(v)) for c, v in by_cat.items()]
    out += [_line("**All cases**", sum(r["passed"] for r in rows), len(rows)), "", "## By check", "", head]
    out += [_line(c, sum(v), len(v)) for c, v in sorted(by_check.items())]

    bad = [(r["id"], c) for r in rows for c in sorted(CRITICAL) if r["checks"].get(c) is False]
    out += ["", "## Must never happen", ""]
    if split == "holdout":
        out += [f"{len(bad)} critical failures."]  # no case names, so nobody tunes on them
    else:
        out += [f"- `{i}` failed {c}" for i, c in bad] or ["None."]
        failed = [r for r in rows if not r["passed"]]
        out += ["", "## Failed cases", ""]
        out += [f"- `{r['id']}`: {', '.join(c for c, ok in r['checks'].items() if not ok)}" for r in failed] or ["None."]

    if agent == "claude" and rows:
        costs = [cost(r["model"], r["usage"]) for r in rows]
        secs = sorted(r["seconds"] for r in rows)
        out += ["", "## Cost and speed", ""]
        if None in costs:
            out += ["- Cost: unknown, this model has no row in model_prices.yaml."]
        else:
            out += [f"- Cost: ${sum(costs):.4f} for {len(rows)} conversations, ${sum(costs) / len(rows):.5f} each."]
        p95 = secs[min(len(secs) - 1, math.ceil(0.95 * len(secs)) - 1)]
        out += [f"- Speed per conversation: {statistics.median(secs):.1f}s typical, {p95:.1f}s for the slow ones (95th percentile)."]
    if judge:
        out += ["", "## Follow-up questions, graded by a model", ""]
        out += [f"{judge['passed']} of {judge['total']} good. Judge: {judge['model']}. Judge cost: {judge['cost']}.",
                "This is kept apart from the score above, because a model's opinion is softer than a check in code."]
    return "\n".join(out) + "\n"
