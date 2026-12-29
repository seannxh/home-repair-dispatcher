"""Practice mode: a few canned answers, so the page works with no key and no cost. This is not AI.
It goes through the real agent loop and the real tools, which makes it good for trying the page."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from types import SimpleNamespace as Block

from .demo_pros import MADE_UP
from .tools import HOURS

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
JOBS = {"toilet": "toilet_repair", "drain": "drain_clog", "clog": "drain_clog", "faucet": "faucet_replace",
        "disposal": "garbage_disposal_repair", "ac ": "ac_repair", "dryer": "dryer_repair", "outlet": "outlet_replace"}
WANTS_VISIT = ("book", "visit", "come", "send", "schedule")
SOONEST = re.compile(r"\b(soonest|earliest|asap|as soon as|right away|first (open|available))\b")
SAYS_YES = re.compile(r"\b(yes|yeah|yep|yup|sure|ok|okay|please|available|availability|anyone|someone|soonest|asap|when|"
                      r"go ahead|tonight|morning|afternoon|evening|times?)\b")
ONLY_KNOWS = ("Practice mode only knows a few lines, and that isn't one of them. Try a toilet, clogged drain, faucet, "
              "garbage disposal, AC, dryer or outlet. After a plumbing price, say \"book it\" or a day and time like "
              "\"Thursday at 10 AM\". You can also try \"I smell gas\".")


class PracticeModel:
    name = "practice"

    def __init__(self, now=datetime.now):
        self.messages = self
        self.now = now

    def create(self, messages: list[dict], **_) -> Block:
        content = self._next(messages)
        stop = "tool_use" if content[0].type == "tool_use" else "end_turn"
        usage = Block(input_tokens=0, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return Block(content=content, stop_reason=stop, model=self.name, usage=usage)

    def _next(self, messages: list[dict]) -> list[Block]:
        typed = [m["content"].lower() + " " for m in messages if m["role"] == "user" and isinstance(m["content"], str)]
        start = max(i for i, m in enumerate(messages) if m["role"] == "user" and isinstance(m["content"], str))
        everything = [json.loads(r["content"]) for m in messages if m["role"] == "user" and isinstance(m["content"], list)
                      for r in m["content"]]
        results = [json.loads(r["content"]) for m in messages[start + 1:] if m["role"] == "user" for r in m["content"]]
        now = typed[-1]
        job = next((code for text in reversed(typed) for word, code in JOBS.items() if word in text), None)
        day, time = self._day(now), _time(now)
        part = next((p for p in ("morning", "afternoon", "evening") if p in now), None)
        named = next((name for name, *_ in MADE_UP if name.lower() in now), None)
        if named and not time:  # just a name answers "which plumber?"
            time = next((t for t in map(_time, reversed(typed)) if t), None)
        priced = next((r for r in reversed(everything) if "rough_price" in r), None)
        new_job = any(word in now for word in JOBS)
        wants = named or day or time or any(w in now for w in WANTS_VISIT)
        if (time or part) and not day:  # "10 am" answers "what time on Thursday?"
            day = next((d for d in map(self._day, reversed(typed)) if d), None)
        soonest = bool(SOONEST.search(now)) and not day
        wants = wants or soonest
        find = _call("find_pros", job=job, day=day or ("soonest" if soonest else "any"), time=(time if day else None) or part or "any", pro=named or "any")

        if not results:
            if "gas" in now or "rotten egg" in now:
                return [_call("flag_emergency", kind="gas")]
            if "spark" in now or "burning" in now:
                return [_call("flag_emergency", kind="electrical")]
            if not job:
                return [_say(ONLY_KNOWS)]
            if priced and not priced["can_book"] and not new_job:
                return [_say("I can't book that trade yet, only plumbing.")]
            if wants and len(typed) > 1:
                return [find]
            if any(m["role"] == "system" and "tapped Confirm" in m["content"] for m in messages):
                return [_say("Your visit is booked.")]
            if any("proposal_id" in r for r in everything) and not new_job:
                return [_say("Your visit is held but not booked. Tap Confirm visit to book it.")]
            if priced and not new_job:
                return [find] if SAYS_YES.search(now) else [_say(ONLY_KNOWS)]
            return [_call("get_price_range", job=job)]
        last = results[-1]
        if "rough_price" in last:
            if not last["can_book"]:
                return [_say(f"{last['job']} usually runs {last['rough_price']}. I can't book that trade yet, only plumbing.")]
            if wants:
                return [find]
            return [_say(f"{last['job']} usually runs {last['rough_price']}. Want me to find a time?")]
        if "proposal_id" in last:
            return [_say(f"{last['pro']} can come {last['starts']}. Their price is {last['posted_price']}. Tap Confirm visit if that works.")]
        if "pros" in last:
            exact = day and time and sum("pros" in r for r in results) == 1
            if exact and last["pros"]:
                if len(last["pros"]) > 1:
                    return [_say(f"{len(last['pros'])} plumbers are free then. Which one do you want?")]
                return [_call("propose_visit", job=job, slot_id=last["pros"][0]["open"][0]["slot_id"])]
            if exact:
                return [_call("find_pros", job=job, day=day, time="any", pro="any")]
            if "for the day and time they asked" in last.get("tell_them", ""):
                return [_say("Nothing is open then. These are the soonest times. Which one works?")]
            if soonest:
                return [_say(f"{last.get('tell_them', '')} The soonest is {last['first_opening']}. Which time works for you?".strip())]
            if time and day:
                return [_say(f"That time isn't open. Which of these works on {day.title()}?")]
            return [_say(f"What time on {day.title()} works for you?" if day else "Which day and time work for you?")]
        return [_say("I couldn't set that up. What day and time work for you?")]

    def _day(self, text: str) -> str | None:
        for word, ahead in (("today", 0), ("tonight", 0), ("tomorrow", 1)):
            if word in text:
                return f"{self.now() + timedelta(days=ahead):%A}".lower()
        return next((d for d in DAYS if d in text), None)


def _time(text: str) -> str | None:
    found = re.search(r"\b(1[0-2]|[1-9])(?::00)?\s*([ap])\.?m\b", text)
    return f"{found[1]} {found[2].upper()}M" if found and f"{found[1]} {found[2].upper()}M" in HOURS else None


def _call(tool: str, **args) -> Block:
    return Block(type="tool_use", id=f"practice_{tool}", name=tool, input=args)


def _say(text: str) -> Block:
    return Block(type="text", text=text)
