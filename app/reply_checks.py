"""Every check that may change the model's reply before the homeowner sees it. They all live here, and nowhere else.

The prompt already asks for each of these. The checks are plain code for the times the model forgets, so each one is small, does
one thing and leaves a good reply alone. CHECKS at the bottom lists them in the order they run, with the reason for each."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

# 1. No visit we can't book. An offer is something like "I can set up a visit with an electrician".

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


# 2. Water on the loose gets the shut-off first

_WATER_LOOSE = re.compile(r"\bwater('s| is)?\b[^.!?\n]*\b(spreading|pouring|gushing|spraying|flooding|everywhere)\b"
                          r"|\b(overflowing|flooding|gushing|spraying)\b|\bburst\b[^.!?\n]*\b(now|just)\b", re.I)
_SHUT_OFF = re.compile(r"\b(shut|shutting|turn|turned|turning|close)\b[^.!?\n]*\b(off|valve|main)\b", re.I)
_ALREADY_OFF = re.compile(r"\b(i|we|already)\b(?![^.!?\n]*(can'?t|won'?t|couldn'?t))[^.!?\n]*\b(shut|turned)\b[^.!?\n]*\boff\b", re.I)
SHUT_OFF = "Shut the water off now, at the fixture's valve or the main valve."


# 3. A toilet that only keeps running isn't a leak. Any sign that water is getting out, or might, means the shut-off advice stays.

_KEEPS_RUNNING = re.compile(r"\b(runs?|running|ran|refill\w*|trickl\w*|hiss\w*|shut(s|ting)? off|stop(s|ping)?)\b", re.I)
_GETS_OUT = re.compile(
    r"leak|drip|overflow|spill|flood|spray|gush|pour|burst|crack|puddle|soak|spread|clog|plug|\b(wet|damp|floor|tiles?|carpet|ceiling|walls?|stain\w*"
    r"|everywhere|rising|rises|rim|brim|base|back(s|ed|ing) up|all over|over the|(run|runs|running) over|out of|com(es|ing) out)\b", re.I)
_DRY = re.compile(r"\b(not|isn'?t|no|never|nothing('?s)?)\s+((is|any|actually|really)\s+)?(leak(s|ing)?|overflow(s|ing)?|spill(s|ing)?|(water )?on the floor)\b", re.I)
_ASKS_SHUT = re.compile(r"\b(should|do|can|could|how)\b[^.!?\n]*\b(shut|turn)\w*\b[^.!?\n]*\b(off|valve)\b", re.I)
_TELLS_SHUT = re.compile(r"(?<!n't )(?<!not )\b(shut|turn|close)(ting|ing)?\b[^.!?\n]*\b(off|valve|main)\b", re.I)
_NO_NEED = re.compile(r"\b(don'?t (need|have) to|no need)\b", re.I)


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


# 4. A visit needs a day and a time

_WANTS_VISIT = re.compile(r"\b(book|schedule|confirm|set (me|it|us|one) up|send (me |us )?(someone|somebody|a plumber))\b", re.I)
_NOT_NOW = re.compile(r"\b(don'?t|do not|not|no|never|without|before|just a price|only a price)\b", re.I)
_ASKS_WHEN = re.compile(r"\b(what|which)\b[^.!?]*\b(day|time)\b[^.!?]*\?", re.I)
_OFFERS_TO_LOOK = re.compile(r"\s*\b(would you like|do you want|want me|should i|shall i)\b[^.!?]*\b(time|visit|plumber)\b[^.!?]*\?\s*$", re.I)
WHEN = "Which day and time work for you?"


def wants_visit(text: str) -> bool:
    """Did they ask for a visit, and not only a price? The agent puts open times on screen when this is true."""
    return any(_WANTS_VISIT.search(s) and not _NOT_NOW.search(s) for s in re.split(r"(?<=[.!?])\s+|\n+", text.replace("\u2019", "'")))


# 5. Two questions at most in one message

MOST_QUESTIONS = 2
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


# How the checks are listed and run


@dataclass(frozen=True)
class Situation:
    """What a check may look at besides the reply. It comes from the homeowner's words and the tools that ran."""

    heard: str = ""  # the homeowner's newest message
    heard_so_far: str = ""  # everything they typed in this chat
    priced_plumbing_now: bool = False  # a price for a job we can book was looked up for this answer
    only_a_toilet_repair: bool = False  # the one plumbing job priced in this chat


@dataclass(frozen=True)
class Check:
    name: str
    why: str
    when: str  # EVERY_ANSWER, TIMES_ADDED or ASKING
    needed: Callable[[str, Situation], bool]
    fix: Callable[[str], str]


EVERY_ANSWER = "every answer"
TIMES_ADDED = "the code just put open times on screen"
ASKING = "the answer is a question or a no, with no price and no visit"


def _water_is_loose(reply: str, now: Situation) -> bool:
    already_off = _ALREADY_OFF.search(now.heard.replace("\u2019", "'"))
    return bool(now.priced_plumbing_now and _WATER_LOOSE.search(now.heard) and not already_off and not _SHUT_OFF.search(reply))


CHECKS = (
    Check("no visit we can't book", "The model once offered an electrician's visit, and only plumbing can be booked.",
          EVERY_ANSWER, lambda reply, now: True, keep_honest),
    Check("shut the water off first", "Water that is spreading does more damage every minute, so that comes before the price.",
          EVERY_ANSWER, _water_is_loose, lambda reply: f"{SHUT_OFF} {reply}"),
    Check("no shut-off for a running toilet", "The water stays in the toilet, so it isn't an emergency and shouldn't sound like one.",
          EVERY_ANSWER, lambda reply, now: now.only_a_toilet_repair and only_keeps_running(now.heard_so_far), without_shut_off),
    Check("ask for the day and time", "Product rule: the homeowner picks both before a visit is held.",
          TIMES_ADDED, lambda reply, now: not _ASKS_WHEN.search(reply), lambda reply: f"{_OFFERS_TO_LOOK.sub('', reply)} {WHEN}"),
    Check("two questions at most", "Product rule: more than two in one message feels like a form.",
          ASKING, lambda reply, now: True, at_most_two_questions),
)


def run_checks(reply: str, when: str, now: Situation = Situation()) -> tuple[str, list[str]]:
    """The reply after every check for this moment, and the names of the ones that changed it."""
    changed = []
    for check in CHECKS:
        if check.when == when and check.needed(reply, now):
            fixed = check.fix(reply)
            if fixed != reply:
                changed.append(check.name)
            reply = fixed
    return reply, changed


_SAYS_NO = re.compile(r"^(sorry,? |i'?m sorry,? (but )?)?(i (can'?t|cannot|won'?t)|i'?m not able to)\b", re.I)


def says_no(reply: str) -> bool:
    """A plain no that asks nothing."""
    return "?" not in reply and bool(_SAYS_NO.search(reply.replace("\u2019", "'")))
