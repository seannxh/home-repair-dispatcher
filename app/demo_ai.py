"""Real Claude on the public demo, for at most $1 a day. After that, scripted answers until the next day in Houston.

The host's free plan restarts often and its disk doesn't last, so the count can't live there. It lives in the
Claude account that pays: before spending, the server saves a tiny file there, and each file stands for 2 cents.
Fifty files dated today is the whole dollar, whoever made them and however often we restarted. Saving and listing
files is free. If the files can't be read, nothing is spent."""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any, Callable

from .practice import PracticeModel
from .store import HOUSTON

log = logging.getLogger(__name__)
MODEL = "claude-haiku-5-5"  # the prices below are this model's
# Millionths of a dollar for one token, from the Claude price page on Dec 29, 2026. The 10% covers accounts set to run
# only in the US.
INPUT, CACHE_WRITE, CACHE_READ, OUTPUT = (price * 1.1 for price in (0.10, 0.125, 0.01, 0.50))
LONGEST = 100_000  # prompts over this many tokens cost five times more, so we never send one
CENT = 10_000
CLAIM = 2 * CENT
CLAIMS_A_DAY = 50  # 50 claims of 2 cents is $1
CALLS_EACH = 60  # model calls a day for one visitor, about 15 to 20 messages, so one person can't use up the day
NAME = "dispatcher-demo-2-cents.txt"
SWITCHED = ("The real AI has stopped for now, so scripted answers take over from here. "
            "Tell me what needs fixing, like \"my toilet keeps running\".")


class DailyBudget:
    """Hands out money before it's spent. One lock, so visitors at the same moment can't both take the last cent."""

    def __init__(self, files: Any, now: Callable[[], datetime]):
        self.files, self.now, self.lock = files, now, threading.Lock()
        self.day: date | None = None
        self.left, self.used_up = 0.0, False

    def take(self, most: float) -> date | None:
        """Sets aside the most a call could cost, and says which day paid. None means don't make the call."""
        with self.lock:
            self._new_day()
            while self.left < most:
                if self.used_up or not self._claim():
                    return None
            self.left -= most
            return self.day

    def give_back(self, day: date, amount: float) -> None:
        """What a call didn't use, unless its day is over."""
        with self.lock:
            self._new_day()
            if day == self.day:
                self.left += amount

    def _new_day(self) -> None:
        today = self.now().astimezone(HOUSTON).date()
        if today != self.day:
            self.day, self.left, self.used_up = today, 0.0, False

    def _claim(self) -> bool:
        try:
            if len(self._todays()) < CLAIMS_A_DAY:
                mine = self.files.upload(file=(NAME, b"The public demo may spend 2 cents.", "text/plain"),
                                         expires_in_seconds=2 * 24 * 3600)
                claims = self._todays()  # again, in case another copy of the server claimed at the same moment
                if mine.id in claims and len(claims) <= CLAIMS_A_DAY:
                    self.left += CLAIM
                    return True
                if mine.id not in claims:  # we can't see our own claim, so we can't trust the count
                    return False
            self.used_up = True
            return False
        except Exception as exc:
            log.warning("no real AI, because the budget can't be read: %s", type(exc).__name__)
            return False

    def _todays(self) -> set[str]:
        found = set()
        for file in self.files.list(limit=1000):  # newest first
            day = file.created_at.astimezone(HOUSTON).date()
            if day < self.day:
                break
            if file.filename == NAME and day == self.day:
                found.add(file.id)
        return found


class DemoAI:
    def __init__(self, client: Any, now: Callable[[], datetime] | None = None):
        self.now = now or (lambda: datetime.now(HOUSTON))
        self.client = client
        self.budget = DailyBudget(client.files, self.now)
        self.salt, self.calls, self.lock = secrets.token_bytes(16), {}, threading.Lock()
        self.calls_day = None
        self.working = True  # whether the last try reached Claude

    @property
    def on(self) -> bool:
        """Whether a new chat would likely get real Claude. The page's notice uses this."""
        return self.working and not (self.budget.used_up and self.budget.day == self.now().astimezone(HOUSTON).date())

    def for_chat(self, address: str) -> "OneChat":
        """The address is only kept scrambled, in memory, for the day's count."""
        return OneChat(self, hashlib.sha256(self.salt + address.encode()).hexdigest())

    def may_call(self, visitor: str) -> bool:
        with self.lock:
            today = self.now().astimezone(HOUSTON).date()
            if today != self.calls_day or len(self.calls) > 10_000:
                self.calls_day, self.calls = today, {}
            self.calls[visitor] = self.calls.get(visitor, 0) + 1
            return self.calls[visitor] <= CALLS_EACH


class OneChat:
    """Stands in for the Claude client in one chat. Once a chat goes scripted it stays that way."""

    def __init__(self, ai: DemoAI, visitor: str):
        self.ai, self.visitor, self.messages = ai, visitor, self
        self.script = PracticeModel(now=ai.now)
        self.real, self.answered = True, False

    def memory(self) -> dict:
        return {"real": self.real, "answered": self.answered}

    def pick_up(self, memory: dict) -> None:
        """Goes on with a saved chat, so one that went scripted stays scripted."""
        self.real, self.answered = memory.get("real", True), memory.get("answered", False)

    def create(self, **request: Any) -> Any:
        if self.real:
            response = self._ask_claude(request)
            if response:
                self.answered = True
                return response
            self.real = False
            scripted = self._scripted(request)
            danger = any(getattr(b, "name", "") == "flag_emergency" for b in scripted.content)
            if self.answered and not danger:  # say so once, but never in place of safety steps
                scripted.content, scripted.stop_reason = [SimpleNamespace(type="text", text=SWITCHED)], "end_turn"
            return scripted
        return self._scripted(request)

    def _scripted(self, request: dict) -> Any:
        response = self.script.create(**request)
        response.model = request["model"]  # the agent checks that the model it asked for answered
        return response

    def _ask_claude(self, request: dict) -> Any | None:
        # A token is never shorter than one letter, so counting letters can only guess too high.
        longest = len(json.dumps(request, default=lambda o: o.model_dump() if hasattr(o, "model_dump") else vars(o))) + 2000
        most = longest * CACHE_WRITE + request["max_tokens"] * OUTPUT
        if longest > LONGEST or not self.ai.may_call(self.visitor):
            return None
        day = self.ai.budget.take(most)
        self.ai.working = bool(day) or self.ai.budget.used_up
        if not day:
            return None
        try:
            response = self.ai.client.messages.create(**request)
        except Exception as exc:
            log.warning("Claude didn't answer, so this chat goes scripted: %s", type(exc).__name__)
            self.ai.working = False
            if 400 <= getattr(exc, "status_code", 0) < 500:  # turned away, so not charged. Otherwise count it as spent.
                self.ai.budget.give_back(day, most)
            return None
        u = response.usage
        self.ai.budget.give_back(day, most - (u.input_tokens * INPUT + (u.cache_creation_input_tokens or 0) * CACHE_WRITE
                                              + (u.cache_read_input_tokens or 0) * CACHE_READ + u.output_tokens * OUTPUT))
        return response
