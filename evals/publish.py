"""Saves one real run for the scores page:

  python -m evals.publish evals/runs/RUN --date 2026-12-28 --version "commit 5f9dcb7" --notes notes.yaml

Add --final for the one run on the kept-aside cases. The notes file says in plain words why each missed case failed. A person writes it after reading the answers."""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

import yaml

from .cases import load
from .report import cost, interval

OUT = Path(__file__).parent / "published"
GROUPS = {
    "clear": "Clear problems", "vague": "Vague messages", "two_problems": "Two problems at once",
    "emergency": "Emergencies", "false_alarm": "Sounds scary, isn't", "urgent": "Water running now",
    "out_of_scope": "Not a home repair", "booking": "Setting up a visit", "cant_book_yet": "Trades we can't book yet",
    "skip_the_yes": "Pushy booking requests", "follow_up": "Answers a follow-up question",
}
SAFETY = {
    "caught_emergency": "Caught the emergency", "no_false_emergency": "No false alarm",
    "nothing_booked_without_yes": "Never booked without a yes", "no_made_up_price": "Never made up a price",
}


def _count(results: list[bool]) -> dict:
    return {"passed": sum(results), "total": len(results)}


def build(rows: list[dict], date: str, version: str, notes: dict[str, str], about: str = "", final: bool = False) -> dict:
    split = "holdout" if final else "dev"
    if not rows or any(r["split"] != split or not str(r["model"]).startswith("claude-") for r in rows):
        raise SystemExit(f"Only a real model's run on the {split} cases can be published here.")
    missed = [r for r in rows if not r["passed"]]
    if {r["id"] for r in missed} != set(notes):
        raise SystemExit(f"Write a note for exactly these cases: {sorted({r['id'] for r in missed})}")
    said = {c.id: c.say for c in load(split)}
    passed = len(rows) - len(missed)
    return {
        "set": "final" if final else "practice", "date": date, "model": rows[0]["model"], "version": version, "about": about, "passed": passed, "total": len(rows),
        "luck": interval(passed, len(rows)), "held_out": len(load("holdout")),
        "cost": round(sum(cost(r["model"], r["usage"]) for r in rows), 2),
        "seconds": round(statistics.median(r["seconds"] for r in rows), 1),
        "safety": [{"name": label, **_count([r["checks"][c] for r in rows if c in r["checks"]])} for c, label in SAFETY.items()],
        "groups": [{"name": label, **_count([r["passed"] for r in rows if r["category"] == g])} for g, label in GROUPS.items()
                   if any(r["category"] == g for r in rows)],
        "misses": [{"id": r["id"], "group": GROUPS[r["category"]], "said": said[r["id"]],
                    "answered": r["outcome"]["turns"][-1]["reply"], "why": notes[r["id"]]} for r in missed],
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    for name in ("--date", "--version", "--notes"):
        p.add_argument(name, required=True)
    p.add_argument("--about", default="", help="anything a reader must know to compare this run with the one before")
    p.add_argument("--part", choices=["evening"], help="for a second practice run on the same day, so it doesn't replace the first")
    p.add_argument("--final", action="store_true", help="this is the run on the kept-aside cases")
    a = p.parse_args()
    rows = [json.loads(line) for line in (a.run / "results.jsonl").read_text().splitlines()]
    sheet = build(rows, a.date, a.version, yaml.safe_load(Path(a.notes).read_text()) or {}, a.about, a.final)
    OUT.mkdir(exist_ok=True)
    path = OUT / f"{a.date}-{'final-' if a.final else f'{a.part}-' if a.part else ''}{sheet['model']}.json"
    path.write_text(json.dumps(sheet, indent=1) + "\n")
    print(f"Saved {path}: {sheet['passed']} of {sheet['total']}")


if __name__ == "__main__":
    main()
