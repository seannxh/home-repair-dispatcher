"""Where chats live between messages: in this server's memory by default, or in PostgreSQL when DATABASE_URL is set.

Both answer the same calls, so the web server doesn't care which one it has. take() claims a chat for one message and done()
lets it go."""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from .agent import Dispatcher
from .db import Postgres
from .demo_pros import coming_week, fill
from .store import HOUSTON, Store

log = logging.getLogger(__name__)
KEEP_DAYS = 30  # a saved chat ends this long after its last message. The public demo gives its own, much shorter time.
ANSWERING_MINUTES = 4  # longer than one model call can take. Renewed before each call, so only a crashed server lets it run out.


class Refused(Exception):
    """A request we turn down. The words are safe to show."""

    def __init__(self, status: int, words: str):
        super().__init__(words)
        self.status, self.words = status, words


def gone() -> Refused:
    return Refused(404, "No chat like that is yours.")


def busy() -> Refused:
    return Refused(409, "I'm still working on your last message.")


def full() -> Refused:
    return Refused(429, "This chat is full. Reload the page to start a new one.")


class Chat:
    """One chat while a request is using it."""

    def __init__(self, store: Store, homeowner_id: int, conversation_id: int, dispatcher: Dispatcher | None = None):
        self.store, self.homeowner_id, self.conversation_id = store, homeowner_id, conversation_id
        self.dispatcher = dispatcher
        # For a saved chat: this request's claim on it, how many messages it had, and the taps on Confirm the agent is hearing about now
        self.claim, self.had, self.told = "", 0, []


class SavedChats:
    """Chats in PostgreSQL. This server keeps nothing between messages, so a restart loses nothing and any server can answer next.

    Only one message at a time is answered in a chat, but no lock is held on the database while the model thinks. The chat's row
    says who is answering and until when, and a server that lost its claim can't save over the one that took it."""

    def __init__(self, base: Postgres, make: Callable[..., Dispatcher], keep: timedelta, most_messages: int, own_world: bool,
                 most_chats: int | None = None, now: Callable[[], datetime] | None = None):
        self.base, self.make, self.keep, self.most_messages = base, make, keep, most_messages
        self.own_world, self.most_chats = own_world, most_chats  # on the public demo, every chat gets its own plumbers
        self.now = now or (lambda: datetime.now(HOUSTON))
        self.tidied, self.week_opened, self.opening = 0.0, None, threading.Lock()
        self.shared = None if own_world else self._shared_world()
        self.tidy()

    def _shared_world(self) -> int:
        with self.base.only_one_server() as tx:
            found = tx.one("SELECT id FROM worlds WHERE shared")
            if found:
                return found["id"]
            world = tx.one("INSERT INTO worlds (shared) VALUES (true) RETURNING id")["id"]
        return world

    def _open_the_week(self) -> None:
        """The shared plumbers stay, and once a day their times for the coming week are added."""
        today = self.now().astimezone(HOUSTON).date()
        if self.own_world or self.week_opened == today:
            return
        # This holds one connection and needs a second, so one visitor does it and the rest wait here without holding any.
        with self.opening:
            if self.week_opened == today:
                return
            store = Store(base=self.base, world=self.shared, now=self.now)
            with self.base.only_one_server() as tx:
                empty = tx.one("SELECT count(*) AS n FROM pros WHERE world_id = ?", (self.shared,))["n"] == 0
                fill(store) if empty else store.open_times(coming_week(store))
            self.week_opened = today

    def start(self, guest: str | None, address: str) -> tuple[int, str | None]:
        """The new chat, and a cookie to set if this visitor doesn't have one we know."""
        self.tidy()
        self._open_the_week()
        cookie = None
        with self.base.transaction() as tx:
            homeowner = guest and tx.one("SELECT id FROM users WHERE guest_hash = ? FOR UPDATE", (_scramble(guest),))
            if not homeowner:
                cookie = secrets.token_urlsafe(32)
                homeowner = tx.one("INSERT INTO users (role, name, guest_hash) VALUES ('homeowner', 'Guest', ?) RETURNING id", (_scramble(cookie),))
            world = self.shared or tx.one("INSERT INTO worlds DEFAULT VALUES RETURNING id")["id"]
            chat = tx.one("INSERT INTO conversations (world_id, homeowner_id, used_at, expires_at) VALUES (?, ?, ?, ?) RETURNING id",
                          (world, homeowner["id"], self.now(), self.now() + self.keep))["id"]
        if self.own_world:
            fill(Store(base=self.base, world=world, now=self.now))
        return chat, cookie

    _MINE = "id = ? AND expires_at > ? AND homeowner_id = (SELECT id FROM users WHERE guest_hash = ?)"

    def find(self, conversation_id: int, guest: str | None) -> Chat:
        with self.base.transaction() as tx:
            row = tx.one(f"UPDATE conversations SET used_at = ?, expires_at = ? WHERE {self._MINE} RETURNING id, world_id, homeowner_id",
                         (self.now(), self.now() + self.keep, conversation_id, self.now(), _scramble(guest or "")))
        if not row:
            raise gone()
        return Chat(Store(base=self.base, world=row["world_id"], now=self.now), row["homeowner_id"], row["id"])

    def take(self, conversation_id: int, guest: str | None, address: str) -> Chat:
        """Claims the chat for one message, in one statement, so two servers can't both get it."""
        now, claim = self.now(), secrets.token_hex(8)
        with self.base.transaction() as tx:
            row = tx.one(
                "UPDATE conversations SET answering = ?, answering_until = ?, sent = sent + 1, used_at = ?, expires_at = ? "
                f"WHERE {self._MINE} AND (answering IS NULL OR answering_until <= ?) AND sent < ? RETURNING *",
                (claim, now + timedelta(minutes=ANSWERING_MINUTES), now, now + self.keep, conversation_id, now, _scramble(guest or ""), now,
                 self.most_messages))
            if row:
                messages = tx.all("SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY n", (conversation_id,))
                tapped = tx.all("SELECT b.id, p.id AS visit FROM bookings b JOIN proposals p ON p.id = b.proposal_id "
                                "WHERE p.conversation_id = ? AND NOT b.agent_told ORDER BY b.id", (conversation_id,))
        if not row:
            self.find(conversation_id, guest)  # says so if it isn't theirs
            with self.base.transaction() as tx:
                sent = tx.one("SELECT sent FROM conversations WHERE id = ?", (conversation_id,))
            raise full() if sent and sent["sent"] >= self.most_messages else busy()
        store = Store(base=self.base, world=row["world_id"], now=self.now)
        memory = row["memory"] or {}
        agent = self.make(store, row["homeowner_id"], address, conversation_id)
        agent.pick_up(messages, memory.get("agent", {}))
        if hasattr(agent.client, "pick_up"):
            agent.client.pick_up(memory.get("client", {}))
        visits = {v["id"]: v for v in store.visits(conversation_id)}
        for tap in tapped:  # taps on Confirm since the agent last heard from us
            agent.tell_booked(visits[tap["visit"]])
        chat = Chat(store, row["homeowner_id"], conversation_id, agent)
        chat.claim, chat.had, chat.told = claim, len(messages), [tap["id"] for tap in tapped]
        agent.before_each_call = lambda: self._still_mine(chat)
        return chat

    def _still_mine(self, chat: Chat) -> None:
        with self.base.transaction() as tx:
            if not tx.run("UPDATE conversations SET answering_until = ? WHERE id = ? AND answering = ?",
                          (self.now() + timedelta(minutes=ANSWERING_MINUTES), chat.conversation_id, chat.claim)):
                raise RuntimeError("this chat ended, or another server took it over")

    def done(self, chat: Chat, worked: bool) -> None:
        """Saves the new messages and lets the chat go, together. After a failure only the claim goes, so the chat stays as it was."""
        agent = chat.dispatcher
        with self.base.transaction() as tx:
            if not worked:
                tx.run("UPDATE conversations SET answering = NULL, answering_until = NULL WHERE id = ? AND answering = ?",
                       (chat.conversation_id, chat.claim))
                return
            memory = {"agent": agent.memory(), "client": agent.client.memory() if hasattr(agent.client, "memory") else {}}
            if not tx.run("UPDATE conversations SET answering = NULL, answering_until = NULL, memory = ? WHERE id = ? AND answering = ?",
                          (json.dumps(memory), chat.conversation_id, chat.claim)):
                raise RuntimeError("this chat ended, or another server took it over")
            tx.many("INSERT INTO messages (conversation_id, n, role, content) VALUES (?, ?, ?, ?)",
                    [(chat.conversation_id, n, m["role"], json.dumps(_plain(m["content"])))
                     for n, m in enumerate(agent.messages[chat.had:], start=chat.had)])
            for booking in chat.told:
                tx.run("UPDATE bookings SET agent_told = true WHERE id = ?", (booking,))

    def booked(self, chat: Chat, visit: dict) -> None:
        """Nothing to do: the booking itself remembers that the agent hasn't heard yet."""

    def tidy(self, at_most_every: float = 0) -> None:
        """Deletes chats past their end date. A problem here is logged and tried again later, and never stops a visitor."""
        if time.monotonic() - self.tidied < at_most_every:
            return
        self.tidied = time.monotonic()
        try:
            with self.base.transaction() as tx:
                over = [row["id"] for row in tx.all("SELECT id FROM conversations WHERE expires_at <= ? ORDER BY id FOR UPDATE SKIP LOCKED", (self.now(),))]
                if self.most_chats is not None:
                    over += [row["id"] for row in tx.all("SELECT id FROM conversations WHERE expires_at > ? ORDER BY used_at DESC, id DESC OFFSET ? "
                                                         "FOR UPDATE SKIP LOCKED", (self.now(), self.most_chats - 1))]
                if over:
                    _forget(tx, over)
        except Exception:
            log.exception("old chats weren't deleted this time")


def _forget(tx: Any, chats: list[int]) -> None:
    """Deletes the chats, their messages and holds, and any plumbers made just for them. A visit booked with the shared
    plumbers stays, without its chat."""
    rows = tx.all("SELECT c.homeowner_id, c.world_id, w.shared FROM conversations c JOIN worlds w ON w.id = c.world_id WHERE c.id = ANY(?)", (chats,))
    own = [row["world_id"] for row in rows if not row["shared"]]
    people = [row["homeowner_id"] for row in rows]
    tx.run("DELETE FROM bookings b USING proposals p, conversations c WHERE p.id = b.proposal_id AND c.id = p.conversation_id "
           "AND c.id = ANY(?) AND c.world_id = ANY(?)", (chats, own))
    tx.run("DELETE FROM proposals p WHERE conversation_id = ANY(?) AND NOT EXISTS (SELECT 1 FROM bookings b WHERE b.proposal_id = p.id)", (chats,))
    tx.run("DELETE FROM conversations WHERE id = ANY(?)", (chats,))
    tx.run("DELETE FROM users WHERE id IN (SELECT user_id FROM pros WHERE world_id = ANY(?))", (own,))
    tx.run("DELETE FROM worlds WHERE id = ANY(?)", (own,))
    tx.run("DELETE FROM users u WHERE id = ANY(?) AND NOT EXISTS (SELECT 1 FROM conversations c WHERE c.homeowner_id = u.id) "
           "AND NOT EXISTS (SELECT 1 FROM bookings b WHERE b.homeowner_id = u.id)", (people,))


def _scramble(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()


def _plain(content: Any) -> Any:
    """A message as plain data, the same way the Claude library writes it when it sends it."""
    if isinstance(content, str):
        return content
    return [b if isinstance(b, dict)
            else b.model_dump(mode="json", exclude_unset=True, by_alias=True, exclude=getattr(b, "__api_exclude__", None)) if hasattr(b, "model_dump")
            else vars(b) for b in content]
