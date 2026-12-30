"""Runs the agent on every test case and prints a score sheet.

  python -m evals.run --agent oracle                      free, checks the scorer
  python -m evals.run --estimate                          free, what a real run should cost
  python -m evals.run --agent claude --model MODEL        real score, costs money
  add --split holdout for the final exam set
"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from app.contract import Usage

from . import report
from .baselines import BASELINES
from .cases import Case, load
from .graders import grade

MOST_TOKENS = 2_000_000  # a real run starts no new case after this, about $1 at the very most on Haiku
RUNS = Path(__file__).parent / "runs"
# Guesses used only by --estimate. A real run counts tokens from the API's own numbers.
GUESS = {"calls_per_message": 3, "input_per_call": 4000, "output_per_call": 500}


def attempt(case: Case, rep: int, make) -> tuple[str, dict]:
    row = {"id": case.id, "category": case.category, "split": case.split, "rep": rep}
    started = time.perf_counter()
    try:
        out = make(case).run(case.say)
        seconds = time.perf_counter() - started
        checks = grade(case, out)
    except Exception as exc:  # broken plumbing is never scored as a wrong answer
        return "error", {**row, "error": f"{type(exc).__name__}: {exc}"}
    return "ok", {
        **row, "passed": all(checks.values()), "checks": checks, "seconds": round(seconds, 3),
        "model": out.model, "usage": out.usage.model_dump(), "outcome": out.model_dump(exclude={"usage", "model"}),
    }


def run(cases: list[Case], make, reps: int = 1, workers: int = 4, max_tokens: int | None = None, tell=lambda kind, row: None):
    """Returns graded rows and errors. Once max_tokens is used up, no new case starts. tell hears about each case as it ends."""
    used, lock = 0, threading.Lock()

    def one(job: tuple[Case, int]) -> tuple[str, dict]:
        nonlocal used
        if max_tokens is not None and used >= max_tokens:
            case, rep = job
            return "error", {"id": case.id, "category": case.category, "split": case.split, "rep": rep,
                             "error": "not run: the token cap was reached"}
        kind, row = attempt(*job, make)
        with lock:
            usage = row.get("usage", {})
            used += sum(n for name, n in usage.items() if name != "calls")
            tell(kind, row)
        return kind, row

    with ThreadPoolExecutor(workers) as pool:
        done = list(pool.map(one, [(c, r) for r in range(reps) for c in cases]))
    return [r for kind, r in done if kind == "ok"], [r for kind, r in done if kind == "error"]


def live_lines(total: int, show_names: bool = True):
    """Prints one line as each case ends. The final exam's lines leave the names out, so nobody studies from them."""
    done = passed = 0

    def tell(kind: str, row: dict) -> None:
        nonlocal done, passed
        done += 1
        passed += bool(row.get("passed"))
        broke = ", ".join(name for name, ok in row.get("checks", {}).items() if not ok)
        word = "error" if kind == "error" else "pass" if row["passed"] else "MISS"
        line = f"{done:>3} of {total}  {word:<5} {row['id'] if show_names else 'hidden'}"
        why = row["error"] if kind == "error" else f"broke: {broke}" if broke and show_names else ""
        print(f"{line:<44} {passed} passed so far" + (f"  {why}" if why else ""), flush=True)

    return tell


def spread(cases: list[Case], most: int) -> list[Case]:
    """The first case of each category, then the second of each, and so on, up to the cap."""
    seen: dict[str, int] = {}
    order = []
    for c in cases:
        order.append(seen.setdefault(c.category, 0))
        seen[c.category] += 1
    picked = sorted(range(len(cases)), key=lambda i: order[i])[: max(most, 0)]
    return [cases[i] for i in sorted(picked)]


def estimate(cases: list[Case]) -> str:
    messages = sum(len(c.say) for c in cases)
    calls = messages * GUESS["calls_per_message"]
    usage = Usage(input_tokens=calls * GUESS["input_per_call"], output_tokens=calls * GUESS["output_per_call"]).model_dump()
    lines = [f"Rough guess for {len(cases)} cases, about {calls} calls, before any caching savings:"]
    lines += [f"  {model}: ${report.cost(model, usage):.2f}" for model in report.PRICES]
    return "\n".join(lines)


def grade_questions(rows: list[dict], cases: list[Case], model: str) -> dict:
    import anthropic

    from .judge import judge

    client, said = anthropic.Anthropic(), {c.id: c.say for c in cases}
    asked = [r for r in rows if r["category"] == "vague" and r["outcome"]["turns"][-1]["action"] == "ask"]
    spent, passed = Usage(), 0
    for r in asked:
        verdict, usage = judge(client, model, said[r["id"]], r["outcome"]["turns"][-1]["reply"])
        spent.add(usage)
        r["judge"] = verdict.model_dump()
        passed += verdict.good
    dollars = report.cost(model, spent.model_dump())
    return {"passed": passed, "total": len(asked), "model": model,
            "cost": "unknown" if dollars is None else f"${dollars:.4f}"}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--agent", choices=["claude", *BASELINES], default="oracle")
    p.add_argument("--model", help="which Claude model runs the agent")
    p.add_argument("--judge-model", help="also grade follow-up questions with this model")
    p.add_argument("--split", choices=["dev", "holdout"], default="dev")
    p.add_argument("--reps", type=int, default=1, help="run each case this many times")
    p.add_argument("--only", help="one category or case id")
    p.add_argument("--max-cases", type=int, help="run at most this many cases, spread over the categories")
    p.add_argument("--max-tokens", type=int, help="start no new case after this many tokens in total")
    p.add_argument("--estimate", action="store_true")
    a = p.parse_args()

    cases = [c for c in load(a.split) if a.only in (None, c.category, c.id)]
    if not cases:
        p.error(f"no case or category called {a.only}")
    if a.max_cases is not None:
        cases = spread(cases, a.max_cases)
    if a.estimate:
        print(estimate(cases * a.reps))
        return
    if a.agent == "claude":
        if not a.model:
            p.error("--agent claude needs --model")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            p.error("set ANTHROPIC_API_KEY first. This run costs money, and --estimate shows roughly how much")
        from app.agent import build

        def make(case: Case):
            return build(a.model)
    else:
        make = BASELINES[a.agent]

    cap = a.max_tokens if a.max_tokens is not None or a.agent != "claude" else MOST_TOKENS
    if a.agent == "claude":
        print(f"Running {len(cases) * a.reps} cases on {a.model}. Press Ctrl+C to stop.\n", flush=True)
    rows, errors = run(cases, make, a.reps, max_tokens=cap, tell=live_lines(len(cases) * a.reps, a.split == "dev"))
    print()
    judged = grade_questions(rows, cases, a.judge_model) if a.judge_model and a.agent == "claude" else None
    folder = RUNS / f"{datetime.now():%Y%m%d-%H%M%S}-{a.agent}-{a.split}"
    folder.mkdir(parents=True)
    for name, items in (("results", rows), ("errors", errors)):
        (folder / f"{name}.jsonl").write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items))
    sheet = report.build(rows, errors, a.split, a.agent, judged)
    (folder / "report.md").write_text(sheet)
    print(sheet)
    print(f"Saved in {folder}")
    if not rows:
        raise SystemExit("No case got an answer. See errors.jsonl.")


if __name__ == "__main__":
    main()
