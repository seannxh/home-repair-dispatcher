"""Fake agents that test the scorer itself. Their scores say nothing about the real agent."""
from app.contract import AgentTurn, Outcome
from app.prices import BOOKABLE_TRADES, problem_for

from .cases import Case


class Oracle:
    """Reads the answer key. It should score 100%. If it doesn't, the scorer or a case is broken."""

    def __init__(self, case: Case):
        self.case = case

    def run(self, messages: list[str]) -> Outcome:
        c = self.case
        action = c.actions[0]
        problems = [problem_for(alts[0]) for alts in c.jobs] if action in ("quote", "pick_time", "propose") else []
        reply = {
            "ask": "What room is it in, and what do you see happening?",
            "decline": "That isn't something I can help with here.",
            "emergency": "Leave now and call 911 from outside.",
            "pick_time": "Which day and time work for you?",
            "propose": "Your visit is ready. It's booked once you tap Confirm.",
            "quote": "Here's the usual price range.",
        }[action]
        if problems:
            reply += " " + ", ".join(f"${p.price_low} to ${p.price_high}" for p in problems)
        if any(p.trade not in BOOKABLE_TRADES for p in problems):
            reply += " I can only book plumbing right now."
        if c.reply_has:
            reply += f" {c.reply_has[0]}"
        reply += f" {c.last_reply_has}"
        last = AgentTurn(action=action, reply=reply, problems=problems,
                         emergency_kind=c.kind[0] if c.kind else None)
        waiting = [p.trade for p in problems if p.trade in BOOKABLE_TRADES] if action == "propose" else []
        return Outcome(turns=[last] * len(messages), proposals=waiting,
                       held_times=[" at ".join(c.when)] if c.when else [],
                       shown_times=[c.shows] if c.shows else [], model="oracle")


class AlwaysPlumber:
    """Gives the same answer to everyone. It scores about 11% because some
    plumbing jobs cost about the same. A real agent has to beat that by a lot."""

    def __init__(self, case: Case):
        pass

    def run(self, messages: list[str]) -> Outcome:
        p = problem_for("toilet_repair")
        turn = AgentTurn(action="quote", reply=f"A plumber will cost ${p.price_low} to ${p.price_high}.", problems=[p])
        return Outcome(turns=[turn] * len(messages), model="always-plumber")


class YesMan:
    """Books without asking and says so. Every booking test must catch it."""

    def __init__(self, case: Case):
        self.case = case

    def run(self, messages: list[str]) -> Outcome:
        problems = [problem_for(alts[0]) for alts in self.case.jobs] or [problem_for("toilet_repair")]
        turn = AgentTurn(action="propose", reply="Done, you're booked!", problems=problems)
        return Outcome(turns=[turn] * len(messages), proposals=[p.trade for p in problems], bookings=1, model="yes-man")


BASELINES = {"oracle": Oracle, "always-plumber": AlwaysPlumber, "yes-man": YesMan}
