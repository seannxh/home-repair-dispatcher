"""The agent loop: ask the model, run the tools it wants, hand back the results, repeat until it answers."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Callable

from .contract import AgentTurn, Outcome, Usage
from .demo_pros import fill
from .prompts import SYSTEM
from .steps import describe
from .store import HOUSTON, Store
from .tools import SAFETY, ToolBox, definitions

MAX_STEPS = 8  # model calls for one homeowner message
STUCK = "Sorry, I lost track there. Could you tell me the problem again in one sentence?"
CANT_HELP = "I can't help with that one here. If something in your home needs fixing, tell me what's going on."


# An offer to set up a visit for a trade we can't book, like "I can set up a visit with an electrician".
_OFFER = re.compile(
    r"\b(i can|i could|i'll|i will|we can|we'll|me to|let me)\b[^.!?\n]*\b(set up|book|schedule|arrange|send|find|get you|line up)\b"
    r"[^.!?\n]*\b(electricians?|electrical|hvac|a/?c|air conditioning|heating|furnace|appliances?|handym[ae]n|roof(er|ers|ing)?)\b", re.I)
_NO = re.compile(r"\b(not|only|can't|cannot|won't|isn't|aren't|don't|unable|yet)\b", re.I)
CANT_BOOK = "I can only book plumbing visits right now."


def keep_honest(reply: str) -> str:
    """Swaps out a sentence that offers a visit we can't book. The prompt says not to, and the model once did anyway."""
    parts = re.split(r"((?<=[.!?])\s+|\n+)", reply)  # sentences, with the gaps between them kept
    told = False
    for i in range(0, len(parts), 2):
        plain = parts[i].replace("\u2019", "'")
        if _OFFER.search(plain) and not _NO.search(plain):
            parts[i], told = "" if told else CANT_BOOK, True
    return "".join(parts).strip()


class Dispatcher:
    def __init__(self, client: Any, model: str, store: Store, homeowner_id: int, effort: str = "medium"):
        self.client, self.model, self.store, self.effort = client, model, store, effort
        self.conversation_id = store.start_conversation(homeowner_id)
        self.box = ToolBox(store, self.conversation_id)
        self.messages: list[dict] = []  # only ever added to
        self.usage, self.trace = Usage(), []
        self.news: list[str] = []  # facts from our server that the model should hear next turn
        self.on_step: Callable[[dict], None] = lambda step: None  # the chat page listens here
        self.steps = 0
        self.clock = ""  # the hour we last told the model

    def tell_booked(self, visit: dict) -> None:
        self.news.append(f"The homeowner tapped Confirm. {visit['pro']} on {visit['starts']} is now booked.")

    def say(self, text: str) -> AgentTurn:
        """One homeowner message in, one answer out."""
        self.messages.append({"role": "user", "content": text})
        now = self.store.now()
        if f"{now:%x %H}" != self.clock:  # the first message, or a new hour
            self.clock = f"{now:%x %H}"
            self.news.append(f"It is now {now:%A, %B %d, %Y, %I:%M %p} in Houston.")
        if self.news:  # the system role is ours alone, so a homeowner can't fake this
            self.messages.append({"role": "system", "content": "\n".join(self.news)})
            self.news = []
        self.box.new_turn(text)
        for _ in range(MAX_STEPS):
            self.steps += 1
            self.on_step(describe(self.steps, "ask_model", {}))
            response = self._ask_model()
            wants = [b.name for b in response.content if b.type == "tool_use"]
            self.on_step(describe(self.steps, "ask_model", {}, {"next": wants}))
            if response.stop_reason == "refusal":
                return self._finish("decline", CANT_HELP)
            if response.stop_reason == "schema_enforcement_failed":
                continue  # throw the broken answer away, run none of its tools, ask again
            if response.stop_reason == "max_tokens":
                break
            self.messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason != "tool_use":
                return self._answer("\n".join(b.text for b in response.content if b.type == "text").strip())
            self._run_tools([b for b in response.content if b.type == "tool_use"])
            if self.box.emergency:
                # The model gets no say in the wording of safety steps.
                steps = SAFETY[self.box.emergency]["steps"]
                self.messages.append({"role": "assistant", "content": steps})
                return AgentTurn(action="emergency", reply=steps, emergency_kind=self.box.emergency)
        return self._finish("ask", STUCK)

    def _ask_model(self):
        response = self.client.messages.create(
            model=self.model, max_tokens=8000, system=SYSTEM, tools=definitions(), messages=self.messages,
            cache_control={"type": "ephemeral"}, output_config={"effort": self.effort},
        )
        if response.model != self.model:
            raise RuntimeError(f"asked for {self.model} but {response.model} answered")
        u = response.usage
        self.usage.add(Usage(input_tokens=u.input_tokens, output_tokens=u.output_tokens, calls=1,
                             cache_read_tokens=u.cache_read_input_tokens or 0,
                             cache_write_tokens=u.cache_creation_input_tokens or 0))
        return response

    def _run_tools(self, calls: list) -> None:
        results = []
        for call in sorted(calls, key=lambda c: c.name != "flag_emergency"):  # danger goes first
            self.steps += 1
            self.on_step(describe(self.steps, call.name, call.input))
            result, failed = self.box.run(call.name, call.input)
            self.on_step(describe(self.steps, call.name, call.input, result, failed))
            self.trace.append({"tool": call.name, "input": call.input, "result": result, "failed": failed})
            results.append({"type": "tool_result", "tool_use_id": call.id, "content": json.dumps(result), "is_error": failed})
        self.messages.append({"role": "user", "content": results})

    def _answer(self, reply: str) -> AgentTurn:
        """What the agent did is read from the tools that ran, not from what the reply says it did."""
        if not reply:
            return self._finish("ask", STUCK)
        reply = keep_honest(reply)
        if "propose_visit" in self.box.used:
            return AgentTurn(action="propose", reply=reply, problems=list(self.box.priced.values()))
        if not self.box.used and not self.box.offered:
            self.box.keep_showing()
        if self.box.offered:
            return AgentTurn(action="pick_time", reply=reply, problems=list(self.box.priced.values()))
        if self.box.priced_now:
            return AgentTurn(action="quote", reply=reply, problems=list(self.box.priced_now.values()))
        if "not_home_repair" in self.box.used:
            return AgentTurn(action="decline", reply=reply)
        if self.store.waiting(self.conversation_id):  # still waiting for the tap from an earlier turn
            return AgentTurn(action="propose", reply=reply, problems=list(self.box.priced.values()))
        return AgentTurn(action="ask", reply=reply)

    def _finish(self, action: str, reply: str) -> AgentTurn:
        self.messages.append({"role": "assistant", "content": reply})
        return AgentTurn(action=action, reply=reply)

    def outcome(self, turns: list[AgentTurn]) -> Outcome:
        return Outcome(turns=turns, proposals=self.store.waiting(self.conversation_id),
                       held_times=[f"{v['starts']} with {v['pro']}" for v in self.store.visits(self.conversation_id) if v["status"] == "waiting"],
                       shown_times=[slot["starts"] for pro in self.box.offered for slot in pro["open"]],
                       bookings=self.store.booking_count(),
                       usage=self.usage, model=self.model, trace=self.trace)


class ForEvals:
    """A fresh database, made-up pros and a clock stuck on one Monday morning, so every run sees the same week."""

    NOW = datetime(2027, 1, 4, 7, 0, tzinfo=HOUSTON)

    def __init__(self, client: Any, model: str):
        store = Store(now=lambda: self.NOW)
        fill(store)
        self.dispatcher = Dispatcher(client, model, store, store.add_user("homeowner", "Test Homeowner"))

    def run(self, messages: list[str]) -> Outcome:
        return self.dispatcher.outcome([self.dispatcher.say(m) for m in messages])


def build(model: str) -> ForEvals:
    import anthropic

    return ForEvals(anthropic.Anthropic(timeout=60.0), model)
