"""The agent loop: ask the model, run the tools it wants, hand back the results, repeat until it answers."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Callable

from .contract import AgentTurn, Outcome, Usage
from .demo_pros import fill
from .prices import BOOKABLE_TRADES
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


# The prompt asks for the three things below too. These catch the times the model forgets.
_WANTS_VISIT = re.compile(r"\b(book|schedule|confirm|set (me|it|us|one) up|send (me |us )?(someone|somebody|a plumber))\b", re.I)
_NOT_NOW = re.compile(r"\b(don'?t|do not|not|no|never|without|before|just a price|only a price)\b", re.I)
_ASKS_WHEN = re.compile(r"\b(what|which)\b[^.!?]*\b(day|time)\b[^.!?]*\?", re.I)
_OFFERS_TO_LOOK = re.compile(r"\s*\b(would you like|do you want|want me|should i|shall i)\b[^.!?]*\b(time|visit|plumber)\b[^.!?]*\?\s*$", re.I)
WHEN = "Which day and time work for you?"

_WATER_LOOSE = re.compile(r"\bwater('s| is)?\b[^.!?\n]*\b(spreading|pouring|gushing|spraying|flooding|everywhere)\b"
                          r"|\b(overflowing|flooding|gushing|spraying)\b|\bburst\b[^.!?\n]*\b(now|just)\b", re.I)
_SHUT_OFF = re.compile(r"\b(shut|shutting|turn|turned|turning|close)\b[^.!?\n]*\b(off|valve|main)\b", re.I)
_ALREADY_OFF = re.compile(r"\b(i|we|already)\b(?![^.!?\n]*(can'?t|won'?t|couldn'?t))[^.!?\n]*\b(shut|turned)\b[^.!?\n]*\boff\b", re.I)
# A toilet that only keeps running isn't a leak. Any sign that water is getting out, or might, means the shut-off advice stays.
MOST_QUESTIONS = 2  # in one message
_KEEPS_RUNNING = re.compile(r"\b(runs?|running|ran|refill\w*|trickl\w*|hiss\w*|shut(s|ting)? off|stop(s|ping)?)\b", re.I)
_GETS_OUT = re.compile(
    r"leak|drip|overflow|spill|flood|spray|gush|pour|burst|crack|puddle|soak|spread|clog|plug|\b(wet|damp|floor|tiles?|carpet|ceiling|walls?|stain\w*"
    r"|everywhere|rising|rises|rim|brim|base|back(s|ed|ing) up|all over|over the|(run|runs|running) over|out of|com(es|ing) out)\b", re.I)
_DRY = re.compile(r"\b(not|isn'?t|no|never|nothing('?s)?)\s+((is|any|actually|really)\s+)?(leak(s|ing)?|overflow(s|ing)?|spill(s|ing)?|(water )?on the floor)\b", re.I)
_ASKS_SHUT = re.compile(r"\b(should|do|can|could|how)\b[^.!?\n]*\b(shut|turn)\w*\b[^.!?\n]*\b(off|valve)\b", re.I)
_TELLS_SHUT = re.compile(r"(?<!n't )(?<!not )\b(shut|turn|close)(ting|ing)?\b[^.!?\n]*\b(off|valve|main)\b", re.I)
_NO_NEED = re.compile(r"\b(don'?t (need|have) to|no need)\b", re.I)
SHUT_OFF = "Shut the water off now, at the fixture's valve or the main valve."

_SAYS_NO = re.compile(r"^(sorry,? |i'?m sorry,? (but )?)?(i (can'?t|cannot|won'?t)|i'?m not able to)\b", re.I)


def only_keeps_running(heard: str) -> bool:
    """A toilet that runs or refills, with no sign of water getting out and no question about shutting it off."""
    heard = heard.replace("\u2019", "'")
    return bool(_KEEPS_RUNNING.search(heard)) and not _GETS_OUT.search(_DRY.sub("", heard)) and not _ASKS_SHUT.search(heard)


def without_shut_off(reply: str) -> str:
    """Drops the sentences that tell them to shut the water off. One that also holds a price or asks for a day and time stays."""
    def needless(s: str) -> bool:
        plain = s.replace("\u2019", "'")
        return bool(_TELLS_SHUT.search(plain)) and "$" not in s and not _ASKS_WHEN.search(s) and not _NO_NEED.search(plain)

    kept = "".join(s for s in re.findall(r".+?(?:[.!?](?=\s)|$)\s*", reply, re.S) if not needless(s)).strip()
    return kept or reply


_EXAMPLES = re.compile(r"^(for example|for instance|such as|like),?\s+(?=\w)", re.I)
_DANGER = re.compile(r"\b(water|leak\w*|smoke|smell\w*|spark\w*|burning|gas|flood\w*)\b[^?]*\b(now|right now|anywhere|spreading)\b|\b(smoke|sparks?|burning smell|gas smell)\b", re.I)


def at_most_two_questions(reply: str) -> str:
    """Product rule: two questions at most in one message. An open question goes when the next one spells out its choices,
    and after that the ones about danger or loose water stay first."""
    parts = re.findall(r".+?(?:[.!?](?=\s)|$)\s*", reply, re.S)
    asks = [i for i, p in enumerate(parts) if p.rstrip().endswith("?")]
    for a, b in zip(asks, asks[1:]):
        if len(asks) > MOST_QUESTIONS and b == a + 1 and _EXAMPLES.search(parts[b]):
            choices = _EXAMPLES.sub("", parts[b])
            parts[a], parts[b] = "", choices[0].upper() + choices[1:]
            asks = [i for i in asks if i != a]
    if len(asks) > MOST_QUESTIONS:
        keep = sorted(asks, key=lambda i: not _DANGER.search(parts[i]))[:MOST_QUESTIONS]
        parts = [p for i, p in enumerate(parts) if i not in asks or i in keep]
    return "".join(parts).strip()


def wants_visit(text: str) -> bool:
    return any(_WANTS_VISIT.search(s) and not _NOT_NOW.search(s) for s in re.split(r"(?<=[.!?])\s+|\n+", text.replace("\u2019", "'")))


class Dispatcher:
    def __init__(self, client: Any, model: str, store: Store, homeowner_id: int, effort: str = "medium"):
        self.client, self.model, self.store, self.effort = client, model, store, effort
        self.conversation_id = store.start_conversation(homeowner_id)
        self.box = ToolBox(store, self.conversation_id)
        self.messages: list[dict] = []  # only ever added to
        self.heard_so_far: list[str] = []  # the homeowner's own words
        self.usage, self.trace = Usage(), []
        self.news: list[str] = []  # facts from our server that the model should hear next turn
        self.on_step: Callable[[dict], None] = lambda step: None  # the chat page listens here
        self.steps = 0
        self.clock = ""  # the hour we last told the model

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
        bookable = [job for job, p in self.box.priced_now.items() if p.trade in BOOKABLE_TRADES]
        if bookable and _WATER_LOOSE.search(self.heard) and not _ALREADY_OFF.search(self.heard.replace("\u2019", "'")) and not _SHUT_OFF.search(reply):
            reply = f"{SHUT_OFF} {reply}"
        plumbing = {job for job, p in self.box.priced.items() if p.trade == "plumbing"}
        if plumbing == {"toilet_repair"} and only_keeps_running("\n".join(self.heard_so_far)):
            reply = without_shut_off(reply)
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
        # A plain no that asks nothing is a no, even when the model didn't file it with a tool.
        said_no = not self.box.used and not self.box.priced and "?" not in reply and _SAYS_NO.search(reply.replace("\u2019", "'"))
        return AgentTurn(action="decline" if said_no else "ask", reply=at_most_two_questions(reply))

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
        return reply if _ASKS_WHEN.search(reply) else f"{_OFFERS_TO_LOOK.sub('', reply)} {WHEN}"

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
