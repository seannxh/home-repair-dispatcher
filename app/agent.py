"""The agent loop: ask the model, run the tools it wants, hand back the results, repeat until it answers."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Callable

from .contract import AgentTurn, Outcome, Usage
from .demo_pros import fill
from .prices import BOOKABLE_TRADES
from .prompts import SYSTEM
from .reply_checks import ASKING, EVERY_ANSWER, TIMES_ADDED, Situation, run_checks, says_no, wants_visit
from .steps import describe
from .store import HOUSTON, Store
from .tools import SAFETY, ToolBox, definitions

MAX_STEPS = 8  # model calls for one homeowner message
STUCK = "Sorry, I lost track there. Could you tell me the problem again in one sentence?"
CANT_HELP = "I can't help with that one here. If something in your home needs fixing, tell me what's going on."


class Dispatcher:
    def __init__(self, client: Any, model: str, store: Store, homeowner_id: int, effort: str = "medium",
                 conversation_id: int | None = None):
        self.client, self.model, self.store, self.effort = client, model, store, effort
        self.conversation_id = conversation_id or store.start_conversation(homeowner_id)
        self.box = ToolBox(store, self.conversation_id)
        self.messages: list[dict] = []  # only ever added to
        self.heard_so_far: list[str] = []  # the homeowner's own words
        self.usage, self.trace = Usage(), []
        self.news: list[str] = []  # facts from our server that the model should hear next turn
        self.on_step: Callable[[dict], None] = lambda step: None  # the chat page listens here
        self.before_each_call: Callable[[], None] = lambda: None  # may raise to stop the turn
        self.steps = 0
        self.checks_used: list[str] = []  # names of the reply checks that changed something, for finding out why a reply reads as it does
        self.clock = ""  # the hour we last told the model

    def memory(self) -> dict:
        """What the next message needs besides the messages themselves. Plain data, so it can be saved."""
        return {"steps": self.steps, "clock": self.clock, "news": self.news, "box": self.box.memory()}

    def pick_up(self, messages: list[dict], memory: dict) -> None:
        """Goes on with a saved chat, as if it had never left."""
        self.messages = messages
        self.heard_so_far = [m["content"] for m in messages if m["role"] == "user" and isinstance(m["content"], str)]
        if memory:
            self.steps, self.clock, self.news = memory["steps"], memory["clock"], list(memory["news"])
            self.box.pick_up(memory["box"], self.heard_so_far)

    def tell_booked(self, visit: dict) -> None:
        self.news.append(f"The homeowner tapped Confirm. {visit['pro']} on {visit['starts']} is now booked.")

    def say(self, text: str) -> AgentTurn:
        """One homeowner message in, one answer out."""
        self.heard = text
        self.heard_so_far.append(text)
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
        self.before_each_call()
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
        bookable = [job for job, p in self.box.priced_now.items() if p.trade in BOOKABLE_TRADES]
        plumbing = {job for job, p in self.box.priced.items() if p.trade == "plumbing"}
        reply = self._check(reply, EVERY_ANSWER, Situation(
            heard=self.heard, heard_so_far="\n".join(self.heard_so_far),
            priced_plumbing_now=bool(bookable), only_a_toilet_repair=plumbing == {"toilet_repair"}))
        if bookable and wants_visit(self.heard) and not {"find_pros", "propose_visit"} & set(self.box.used):
            reply = self._ask_when(bookable[0], reply)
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
        # A plain no is a no, even when the model didn't file it with a tool.
        said_no = not self.box.used and not self.box.priced and says_no(reply)
        return AgentTurn(action="decline" if said_no else "ask", reply=self._check(reply, ASKING))

    def _check(self, reply: str, when: str, now: Situation = Situation()) -> str:
        reply, changed = run_checks(reply, when, now)
        self.checks_used += changed
        return reply

    def _ask_when(self, job: str, reply: str) -> str:
        """They asked for a visit and the model only gave a price. Put open times on screen and ask for a day and time."""
        call = {"job": job, "day": "any", "time": "any", "pro": "any"}
        self.steps += 1
        self.on_step(describe(self.steps, "find_pros", call))
        result, failed = self.box.run("find_pros", call)
        self.on_step(describe(self.steps, "find_pros", call, result, failed))
        self.trace.append({"tool": "find_pros", "input": call, "result": result, "failed": failed})
        if failed or not self.box.offered:
            return reply
        self.news.append("The app put open times on their screen and asked which day and time work.")
        return self._check(reply, TIMES_ADDED)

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
