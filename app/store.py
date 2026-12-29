"""The database, and the one rule that matters most: only a homeowner's yes makes a booking."""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from .prices import BOOKABLE_TRADES, jobs

HOUSTON = ZoneInfo("America/Chicago")
HOLD_MINUTES = 30

SCHEMA = """
CREATE TABLE users (id INTEGER PRIMARY KEY, role TEXT NOT NULL CHECK (role IN ('homeowner', 'pro')), name TEXT NOT NULL);
CREATE TABLE pros (user_id INTEGER PRIMARY KEY REFERENCES users, trade TEXT NOT NULL, rating REAL NOT NULL,
  license_status TEXT NOT NULL DEFAULT 'not checked');
CREATE TABLE services (pro_id INTEGER REFERENCES pros, job TEXT NOT NULL, low INTEGER NOT NULL CHECK (low > 0),
  high INTEGER NOT NULL, PRIMARY KEY (pro_id, job), CHECK (low <= high AND 3 * high <= 5 * low));
CREATE TABLE slots (id INTEGER PRIMARY KEY, pro_id INTEGER NOT NULL REFERENCES pros, starts_at TEXT NOT NULL,
  UNIQUE (pro_id, starts_at));
CREATE TABLE conversations (id INTEGER PRIMARY KEY, homeowner_id INTEGER NOT NULL REFERENCES users, emergency TEXT);
CREATE TABLE proposals (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL REFERENCES conversations,
  job TEXT NOT NULL, slot_id INTEGER NOT NULL REFERENCES slots,
  low INTEGER NOT NULL, high INTEGER NOT NULL, expires_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'replaced', 'booked')));
CREATE TABLE bookings (id INTEGER PRIMARY KEY, proposal_id INTEGER NOT NULL UNIQUE REFERENCES proposals,
  slot_id INTEGER NOT NULL UNIQUE REFERENCES slots, booked_at TEXT NOT NULL);
"""


class NotAllowed(Exception):
    """The server said no. The message is safe to show."""


def _one_at_a_time(method):
    """Web requests run on several threads and share one database connection, so each call takes a turn."""
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return locked


class Store:
    def __init__(self, path: str = ":memory:", now: Callable[[], datetime] | None = None):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self.now = now or (lambda: datetime.now(HOUSTON))

    @_one_at_a_time
    def add_user(self, role: str, name: str) -> int:
        with self.db:
            return self.db.execute("INSERT INTO users (role, name) VALUES (?, ?)", (role, name)).lastrowid

    @_one_at_a_time
    def add_pro(self, name: str, trade: str, rating: float, prices: dict[str, tuple[int, int]], starts: list[datetime]) -> int:
        pro = self.add_user("pro", name)
        with self.db:
            self.db.execute("INSERT INTO pros (user_id, trade, rating) VALUES (?, ?, ?)", (pro, trade, rating))
            self.db.executemany("INSERT INTO services VALUES (?, ?, ?, ?)", [(pro, j, *p) for j, p in prices.items()])
            self.db.executemany("INSERT INTO slots (pro_id, starts_at) VALUES (?, ?)", [(pro, s.isoformat()) for s in starts])
        return pro

    @_one_at_a_time
    def start_conversation(self, homeowner_id: int) -> int:
        with self.db:
            return self.db.execute("INSERT INTO conversations (homeowner_id) VALUES (?)", (homeowner_id,)).lastrowid

    # What the agent's tools may do

    @_one_at_a_time
    def mark_emergency(self, conversation_id: int, kind: str) -> None:
        with self.db:
            self.db.execute("UPDATE conversations SET emergency = ? WHERE id = ?", (kind, conversation_id))
            self.db.execute("UPDATE proposals SET status = 'replaced' WHERE conversation_id = ? AND status = 'waiting'",
                            (conversation_id,))

    @_one_at_a_time
    def find_pros(self, job: str, day: str, time: str) -> list[dict]:
        """day is any, soonest, today, tomorrow or a weekday. time is any, a part of the day, or an exact hour such as 10 AM."""
        date = {"today": self.now().date(), "tomorrow": self.now().date() + timedelta(days=1)}.get(day)
        parts = {"any": range(24), "morning": range(12), "afternoon": range(12, 17), "evening": range(17, 24)}
        found = []
        for pro in self.db.execute(
            "SELECT u.id, u.name, p.rating, s.low, s.high FROM services s JOIN pros p ON p.user_id = s.pro_id "
            "JOIN users u ON u.id = p.user_id WHERE s.job = ? AND p.trade = ? ORDER BY p.rating DESC",
            (job, jobs()[job]["trade"]),
        ).fetchall():
            open_slots = []
            for slot in self.db.execute(
                "SELECT id, starts_at FROM slots WHERE pro_id = ? AND id NOT IN (SELECT slot_id FROM bookings) "
                "ORDER BY starts_at", (pro["id"],),
            ):
                start = datetime.fromisoformat(slot["starts_at"])
                if start > self.now() and (start.date() == date if date else day in ("any", "soonest", f"{start:%A}".lower())) and (
                        start.hour in parts[time] if time in parts else _hour(start) == time and start.minute == 0):
                    open_slots.append((start, {"slot_id": slot["id"], "starts": _nice(start)}))
            if open_slots:
                found.append((open_slots[0][0], {"name": pro["name"], "rating": pro["rating"], "posted_price": f"${pro['low']} to ${pro['high']}",
                              "open": [s for _, s in (_two_a_day(open_slots) if day == "any" else open_slots)][:4 if day == "soonest" else 6]}))
        if day == "soonest":
            found.sort(key=lambda pro: pro[0])
        return [pro for _, pro in found]

    @_one_at_a_time
    def still_open(self, slot_ids: list[int]) -> set[int]:
        """Which of these times nobody has booked and haven't passed."""
        marks = ",".join("?" * len(slot_ids))
        rows = self.db.execute(f"SELECT id, starts_at FROM slots WHERE id IN ({marks}) AND id NOT IN (SELECT slot_id FROM bookings)", slot_ids)
        return {row["id"] for row in rows if datetime.fromisoformat(row["starts_at"]) > self.now()}

    @_one_at_a_time
    def propose(self, conversation_id: int, job: str, slot_id: int) -> dict:
        """Hold a visit until the homeowner says yes. Holding is not booking."""
        chat = self.db.execute("SELECT emergency FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if chat["emergency"]:
            raise NotAllowed("This chat is about an emergency, so no visit can be set up in it.")
        if jobs()[job]["trade"] not in BOOKABLE_TRADES:
            raise NotAllowed(f"We can't book {jobs()[job]['trade']} jobs yet, only plumbing.")
        row = self.db.execute(
            "SELECT s.starts_at, u.name, v.low, v.high FROM slots s JOIN users u ON u.id = s.pro_id "
            "JOIN services v ON v.pro_id = s.pro_id AND v.job = ? "
            "WHERE s.id = ? AND s.id NOT IN (SELECT slot_id FROM bookings)", (job, slot_id),
        ).fetchone()
        if not row or datetime.fromisoformat(row["starts_at"]) <= self.now():
            raise NotAllowed("That time isn't open for this job. Call find_pros again.")
        expires = self.now() + timedelta(minutes=HOLD_MINUTES)
        with self.db:
            self.db.execute("UPDATE proposals SET status = 'replaced' WHERE conversation_id = ? AND job = ? AND status = 'waiting'",
                            (conversation_id, job))
            proposal = self.db.execute(
                "INSERT INTO proposals (conversation_id, job, slot_id, low, high, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                (conversation_id, job, slot_id, row["low"], row["high"], expires.isoformat())).lastrowid
        return {"proposal_id": proposal, "pro": row["name"], "job": jobs()[job]["label"], "posted_price": f"${row['low']} to ${row['high']}",
                "starts": _nice(datetime.fromisoformat(row["starts_at"]))}

    # What only the homeowner's Confirm button may do. This is never an agent tool.

    @_one_at_a_time
    def confirm(self, proposal_id: int, homeowner_id: int) -> int:
        """Book a held visit. homeowner_id comes from the signed-in session, never from chat text."""
        row = self.db.execute(
            "SELECT p.*, c.homeowner_id FROM proposals p JOIN conversations c ON c.id = p.conversation_id WHERE p.id = ?",
            (proposal_id,)).fetchone()
        if not row or row["homeowner_id"] != homeowner_id:
            raise NotAllowed("No visit like that is waiting for you.")
        if row["status"] != "waiting":
            raise NotAllowed("That visit isn't waiting any more.")
        if datetime.fromisoformat(row["expires_at"]) <= self.now():
            raise NotAllowed("That hold ran out. Ask for a new time.")
        try:
            with self.db:  # both changes happen, or neither does
                booking = self.db.execute("INSERT INTO bookings (proposal_id, slot_id, booked_at) VALUES (?, ?, ?)",
                                          (proposal_id, row["slot_id"], self.now().isoformat())).lastrowid
                self.db.execute("UPDATE proposals SET status = 'booked' WHERE id = ?", (proposal_id,))
        except sqlite3.IntegrityError as exc:
            raise NotAllowed("Someone else just took that time. Pick another one.") from exc
        return booking

    @_one_at_a_time
    def waiting(self, conversation_id: int) -> list[str]:
        """The trade of each visit still waiting for a yes in this chat."""
        rows = self.db.execute("SELECT job FROM proposals WHERE conversation_id = ? AND status = 'waiting' ORDER BY id",
                               (conversation_id,))
        return [jobs()[r["job"]]["trade"] for r in rows]

    @_one_at_a_time
    def visits(self, conversation_id: int) -> list[dict]:
        """Held and booked visits in this chat, with what the homeowner needs to decide."""
        rows = self.db.execute(
            "SELECT p.id, p.job, p.low, p.high, p.status, s.starts_at, u.name, r.rating FROM proposals p "
            "JOIN slots s ON s.id = p.slot_id JOIN users u ON u.id = s.pro_id JOIN pros r ON r.user_id = s.pro_id "
            "WHERE p.conversation_id = ? AND p.status != 'replaced' AND (p.status = 'booked' OR p.expires_at > ?) ORDER BY p.id",
            (conversation_id, self.now().isoformat()))
        return [{"id": r["id"], "pro": r["name"], "rating": r["rating"], "job": jobs()[r["job"]]["label"], "low": r["low"], "high": r["high"],
                 "starts": _nice(datetime.fromisoformat(r["starts_at"])), "status": r["status"]} for r in rows]

    @_one_at_a_time
    def booking_count(self) -> int:
        return self.db.execute("SELECT count(*) FROM bookings").fetchone()[0]


def _two_a_day(slots: list[tuple[datetime, dict]]) -> list[tuple[datetime, dict]]:
    """The first morning time and the first later time of each day, so the choice covers several days."""
    seen, out = set(), []
    for start, slot in slots:
        half = (start.date(), start.hour < 12)
        if half not in seen:
            seen.add(half)
            out.append((start, slot))
    return out


def _hour(start: datetime) -> str:
    return f"{start.hour % 12 or 12} {start:%p}"


def _nice(start: datetime) -> str:
    return f"{start:%A, %b} {start.day} at {start.hour % 12 or 12}:{start:%M} {start:%p}"
