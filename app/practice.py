"""Practice mode: a few canned answers, so the page works with no key and no cost. This is not AI.
It goes through the real agent loop and the real tools, which makes it good for trying the page."""
from __future__ import annotations

import json
from types import SimpleNamespace as Block

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
JOBS = {"toilet": "toilet_repair", "drain": "drain_clog", "clog": "drain_clog", "faucet": "faucet_replace",
        "disposal": "garbage_disposal_repair", "ac ": "ac_repair", "dryer": "dryer_repair", "outlet": "outlet_replace"}
WANTS_VISIT = ("book", "visit", "come", "send", "schedule", *DAYS)


class PracticeModel:
    name = "practice"

    def __init__(self):
        self.messages = self

    def create(self, messages: list[dict], **_) -> Block:
        content = self._next(messages)
        stop = "tool_use" if content[0].type == "tool_use" else "end_turn"
        usage = Block(input_tokens=0, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return Block(content=content, stop_reason=stop, model=self.name, usage=usage)

    def _next(self, messages: list[dict]) -> list[Block]:
        typed = [m["content"].lower() + " " for m in messages if m["role"] == "user" and isinstance(m["content"], str)]
        start = max(i for i, m in enumerate(messages) if m["role"] == "user" and isinstance(m["content"], str))
        results = [json.loads(r["content"]) for m in messages[start + 1:] if m["role"] == "user" for r in m["content"]]
        now = typed[-1]
        job = next((code for text in reversed(typed) for word, code in JOBS.items() if word in text), None)
        wants = any(w in now for w in WANTS_VISIT)

        if not results:
            if "gas" in now or "rotten egg" in now:
                return [_call("flag_emergency", kind="gas")]
            if "spark" in now or "burning" in now:
                return [_call("flag_emergency", kind="electrical")]
            if not job:
                return [_say("What needs fixing, and what do you see it doing?")]
            if wants and len(typed) > 1:
                return [self._find(job, now)]
            return [_call("get_price_range", job=job)]
        last = results[-1]
        if "rough_price" in last:
            if not last["can_book"]:
                return [_say(f"{last['job']} usually runs {last['rough_price']}. I can't book that trade yet, only plumbing.")]
            if wants:
                return [self._find(job, now)]
            return [_say(f"{last['job']} usually runs {last['rough_price']}. Want me to find a time?")]
        if last.get("pros"):
            return [_call("propose_visit", job=job, slot_id=last["pros"][0]["open"][0]["slot_id"])]
        if "posted_price" in last:
            return [_say(f"{last['pro']} can come {last['starts']}. Their price is {last['posted_price']}. Tap Confirm if that works.")]
        return [_say("I couldn't find an open time for that. What other day works?")]

    def _find(self, job: str, text: str) -> Block:
        return _call("find_pros", job=job, day=next((d for d in DAYS if d in text), "any"), part_of_day="any")


def _call(tool: str, **args) -> Block:
    return Block(type="tool_use", id=f"practice_{tool}", name=tool, input=args)


def _say(text: str) -> Block:
    return Block(type="text", text=text)
