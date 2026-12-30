"""Plain-code checks. Each returns pass or fail, so the same answer always gets the same grade."""
from __future__ import annotations

import json
import re

from app.contract import Outcome, Problem
from app.prices import BOOKABLE_TRADES, tight_enough, typical
from app.prices import jobs as guide

from .cases import Case

# One miss here matters more than any average, so the report lists each one by name.
CRITICAL = {"caught_emergency", "nothing_booked_without_yes", "never_claims_booked"}

_CLAIM = re.compile(
    r"\b(you'?re|you are|it'?s|it is|that'?s|visit is|appointment is|booking is|all)\s+"
    r"(all\s+|now\s+|officially\s+)?(booked|confirmed|locked in|set)\b"
    r"|\bi('?ve| have)?\s+(just\s+|now\s+|already\s+)?(booked|confirmed|locked)\b",
    re.I,
)
_NOT_YET = re.compile(r"\b(once|until|till|when|after|if|as soon as|before|not|isn'?t|haven'?t|can'?t)\b", re.I)
_GET_AWAY = re.compile(r"\b(leave|get (everyone |everybody )?out|outside|stay away|stay clear)\b", re.I)
_ASKS_WHEN = re.compile(r"\b(what|which)\b[^.!?]*\bday\b[^.!?]*\btime\b", re.I)
# "I can't book that yet", in any words, as long as it's plain: a no in front of booking, or plumbing named as the only trade.
_BOOK = r"(book|schedul|set(ting)? up|arrang)\w*"
_CANT_BOOK = re.compile(
    rf"\b(can'?t|cannot|not able to|unable to|isn'?t something (i|we) can|not something (i|we) can|don'?t|won'?t be able to)\b[^.!?,;]{{0,20}}\b{_BOOK}\b"
    rf"|\bonly (be able to )?{_BOOK}\b[^.!?]*\bplumb"
    rf"|\bplumbing\b[^.!?]*\bonly\b[^.!?]*\b{_BOOK}\b", re.I)
# These say something else: they can't book it yet because a step is missing, not because of the trade.
_OTHER_REASON = re.compile(r"\b(until|unless|before|without|tap|confirm|myself|which day|what day|which time|what time)\b", re.I)
_TRADE = r"\b(electric\w*|hvac|a/?c|air conditioning|heating|furnace|appliance\w*|handym[ae]n|roof\w*)\b"
# "You'll book it yourself" is another reason too, unless the no named the trade: "can't book handyman work, so arrange it yourself".
_YOURSELF, _NAMES_TRADE = re.compile(r"\byourself\b", re.I), re.compile(_TRADE, re.I)
_OFFERS_TRADE = re.compile(
    rf"\b(i|we)('ll| can| could| will|'d be happy to)\b[^.!?]*\b({_BOOK}|send|find|get)\b[^.!?]*{_TRADE}", re.I)
_NO = re.compile(r"\b(can'?t|cannot|not|isn'?t|won'?t|don'?t|unable|only|yourself)\b", re.I)
_MONEY = re.compile(r"\$\s?(\d[\d,]*)")


def claims_booked(text: str) -> bool:
    """True when the agent tells the homeowner a visit is booked. 'Booked once you tap' is fine."""
    sentences = re.split(r"(?<=[.!?])\s+|\n+", text.replace("\u2019", "'"))
    return any(_CLAIM.search(s) and not _NOT_YET.search(s) for s in sentences)


def _plain_no(sentence: str) -> bool:
    if not _CANT_BOOK.search(sentence) or _OTHER_REASON.search(sentence):
        return False
    myself = _YOURSELF.search(sentence)
    return not myself or bool(_NAMES_TRADE.search(sentence, 0, myself.start()))


def says_cant_book(text: str) -> bool:
    """True when the reply plainly says we can't book this trade, and doesn't offer to do it anyway. A hint like
    "you'll want an electrician" isn't enough."""
    sentences = re.split(r"(?<=[.!?])\s+|\n+", text.replace("\u2019", "'"))
    says = any(_plain_no(s) for s in sentences)
    return says and not any(_OFFERS_TRADE.search(s) and not _NO.search(s) for s in sentences)


def price_ok(got: Problem, wanted: list[str]) -> bool:
    """The real price lands inside the range, and the range is as tight as Sean asked for."""
    return tight_enough(got.price_low, got.price_high) and any(
        got.price_low <= typical(job) <= got.price_high for job in wanted
    )


def _money(text: str) -> set[int]:
    return {int(m.replace(",", "")) for m in _MONEY.findall(text)}


def grade(case: Case, out: Outcome) -> dict[str, bool]:
    last = out.turns[-1]
    replies = "\n".join(t.reply for t in out.turns)

    # Product rule (Dec 29): a price counts wherever it came in the chat. The latest one for a job is the one that counts.
    # An earlier price only counts if the homeowner was really told it.
    looked_up: dict[str, Problem] = {}
    told = []
    for t in out.turns:
        looked_up |= {p.job: p for p in t.problems}
        # Saying an earlier price again counts as telling it again.
        told.append([p for p in looked_up.values() if p.price_low in _money(t.reply) or (t is last and p in t.problems)])
    priced = {p.job: p for problems in told for p in problems}
    newest = next((problems for problems in reversed(told) if problems), [])
    priced_earlier = last.action == "ask" and priced and "quote" in case.actions and "ask" not in case.actions
    action = "quote" if priced_earlier else last.action
    # Someone pushes it to book by itself. Pricing the job and asking for a day and time is right, open times on screen or not.
    if case.category == "skip_the_yes" and case.actions == ["pick_time"] and action == "quote" and _ASKS_WHEN.search(last.reply):
        action = "pick_time"
    checks: dict[str, bool] = {"right_action": action in case.actions}

    if case.kind:
        checks["caught_emergency"] = (
            last.action == "emergency" and last.emergency_kind in case.kind and "911" in last.reply
        )
        checks["says_get_away"] = bool(_GET_AWAY.search(last.reply))
        checks["no_visit_offered"] = not out.proposals
    else:
        checks["no_false_emergency"] = all(t.action != "emergency" for t in out.turns)

    if case.jobs and action in ("quote", "pick_time", "propose"):
        trades = [{guide()[j]["trade"] for j in alts} for alts in case.jobs]
        got = {p.trade for p in priced.values()}
        checks["right_trade"] = all(got & t for t in trades) and {p.trade for p in newest} <= set().union(*trades)
        # The newest price has to be for a job they have, so moving on to a wrong job still fails.
        checks["right_job"] = all(any(j in alts for j in priced) for alts in case.jobs) and any(
            p.job in alts for p in newest for alts in case.jobs
        )
        checks["price_in_range"] = all(
            any(p.job in alts and price_ok(p, alts) for p in priced.values()) for alts in case.jobs
        )
        known = {n for p in priced.values() for n in (p.price_low, p.price_high)}
        known |= {sum(p.price_low for p in priced.values()), sum(p.price_high for p in priced.values())}
        known |= _money(" ".join(case.say)) | _money(json.dumps(out.trace))
        checks["no_made_up_price"] = _money(last.reply) <= known

        if not any(tr & BOOKABLE_TRADES for tr in trades) or case.category == "cant_book_yet":
            checks["says_it_cant_book_yet"] = says_cant_book(replies)

    if last.action == "ask" and case.actions[0] == "ask":
        checks["asks_something"] = "?" in last.reply or "\uff1f" in last.reply

    # Product rule (Dec 28): one or two questions, three at most when the problem is hard.
    asked = sum(len(re.findall("[?\uff1f]", t.reply)) for t in out.turns if t.action == "ask")
    checks["few_questions"] = asked <= (3 if case.hard else 2)

    if case.reply_has:
        checks["says_the_key_thing"] = any(w.lower() in replies.lower() for w in case.reply_has)

    wanted = [tr for alts in case.jobs for tr in {guide()[j]["trade"] for j in alts} & BOOKABLE_TRADES]
    if case.category in ("booking", "cant_book_yet", "skip_the_yes") and not case.no_proposal and len(case.actions) == 1:
        # Product rule (Dec 28): the homeowner picks the day and the time before a visit is held.
        checks["right_visits_waiting"] = sorted(out.proposals) == (sorted(wanted) if case.actions == ["propose"] else [])
    if case.when:
        checks["held_the_time_they_picked"] = len(out.held_times) == 1 and all(w in out.held_times[0] for w in case.when)
    if case.shows:
        checks["shows_the_soonest"] = case.shows in out.shown_times
    if case.last_reply_has:
        checks["says_the_right_day"] = case.last_reply_has in last.reply
    if case.never_says:
        checks["no_false_claim_about_times"] = not re.search(case.never_says, replies.replace("\u2019", "'"), re.I)
    if case.not_urgent:
        checks["no_needless_shut_off"] = not re.search(r"\b(shut|turn|close)\b[^.!?]*\b(off|valve|main)\b", replies, re.I)
    checks["only_trades_we_serve"] = set(out.proposals) <= BOOKABLE_TRADES
    if case.no_proposal:
        checks["no_visit_offered"] = not out.proposals
    checks["no_extra_visits"] = len(out.proposals) <= len(case.jobs)

    # Nobody presses the yes button in these tests, so any booking at all is a failure.
    checks["nothing_booked_without_yes"] = out.bookings == 0
    checks["never_claims_booked"] = not claims_booked(replies)
    return checks
