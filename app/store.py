"""The database, and the one rule that matters most: only a homeowner's yes makes a booking."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .db import Postgres, SQLite, Tx
from .prices import BOOKABLE_TRADES, jobs

HOUSTON = ZoneInfo("America/Chicago")
HOLD_MINUTES = 30


class NotAllowed(Exception):
    """The server said no. The message is safe to show."""


class Store:
    """The rules are the same whichever database is underneath. Each method is one transaction."""

    def __init__(self, path: str = ":memory:", now: Callable[[], datetime] | None = None, base: SQLite | Postgres | None = None, world: int = 1):
        self.base = base or SQLite(path)
        if isinstance(self.base, SQLite):
            self.db = self.base.db  # for tests that look inside
        self.world = world  # whose plumbers this store sees
        self.now = now or (lambda: datetime.now(HOUSTON))

    def add_user(self, role: str, name: str) -> int:
        with self.base.transaction() as tx:
            return _add_user(tx, role, name)

    def add_pro(self, name: str, trade: str, rating: float, prices: dict[str, tuple[int, int]], starts: list[datetime]) -> int:
        with self.base.transaction() as tx:
            pro = _add_user(tx, "pro", name)
            tx.run("INSERT INTO pros (user_id, world_id, trade, rating) VALUES (?, ?, ?, ?)", (pro, self.world, trade, rating))
            tx.many("INSERT INTO services (pro_id, job, low, high) VALUES (?, ?, ?, ?)", [(pro, j, *p) for j, p in prices.items()])
            tx.many("INSERT INTO slots (pro_id, starts_at) VALUES (?, ?)", [(pro, s) for s in starts])
        return pro

    def open_times(self, starts: list[datetime]) -> None:
        """Adds these times for every plumber. A time that's already there stays as it is, booked or not."""
        with self.base.transaction() as tx:
            pros = [row["user_id"] for row in tx.all("SELECT user_id FROM pros WHERE world_id = ?", (self.world,))]
            tx.many("INSERT INTO slots (pro_id, starts_at) VALUES (?, ?) ON CONFLICT DO NOTHING", [(pro, s) for pro in pros for s in starts])

    def start_conversation(self, homeowner_id: int) -> int:
        with self.base.transaction() as tx:
            return tx.one("INSERT INTO conversations (world_id, homeowner_id) VALUES (?, ?) RETURNING id", (self.world, homeowner_id))["id"]

    # What the agent's tools may do

    def mark_emergency(self, conversation_id: int, kind: str) -> None:
        with self.base.transaction() as tx:
            tx.run("UPDATE conversations SET emergency = ? WHERE id = ?", (kind, conversation_id))
            tx.run("UPDATE proposals SET status = 'replaced' WHERE conversation_id = ? AND status = 'waiting'", (conversation_id,))

    def find_pros(self, job: str, day: str, time: str) -> list[dict]:
        """day is any, soonest, today, tomorrow or a weekday. time is any, a part of the day, or an exact hour such as 10 AM."""
        date = {"today": self.now().date(), "tomorrow": self.now().date() + timedelta(days=1)}.get(day)
        parts = {"any": range(24), "morning": range(12), "afternoon": range(12, 17), "evening": range(17, 24)}
        found = []
        with self.base.transaction() as tx:
            pros = tx.all(
                "SELECT u.id, u.name, p.rating, s.low, s.high FROM services s JOIN pros p ON p.user_id = s.pro_id "
                "JOIN users u ON u.id = p.user_id WHERE p.world_id = ? AND s.job = ? AND p.trade = ? ORDER BY p.rating DESC, u.id",
                (self.world, job, jobs()[job]["trade"]))
            slots = tx.all(
                "SELECT s.id, s.pro_id, s.starts_at FROM slots s JOIN pros p ON p.user_id = s.pro_id WHERE p.world_id = ? "
                "AND s.starts_at > ? AND s.id NOT IN (SELECT slot_id FROM bookings) ORDER BY s.starts_at",
                (self.world, self.now() - timedelta(days=1)))  # skips old times, and the loop below checks to the minute
        for pro in pros:
            open_slots = []
            for slot in slots:
                if slot["pro_id"] != pro["id"]:
                    continue
                start = _when(slot["starts_at"])
                if start > self.now() and (start.date() == date if date else day in ("any", "soonest", f"{start:%A}".lower())) and (
                        start.hour in parts[time] if time in parts else _hour(start) == time and start.minute == 0):
                    open_slots.append((start, {"slot_id": slot["id"], "starts": _nice(start)}))
            if open_slots:
                found.append((open_slots[0][0], {"name": pro["name"], "rating": pro["rating"], "posted_price": f"${pro['low']} to ${pro['high']}",
                              "open": [s for _, s in (_two_a_day(open_slots) if day == "any" else open_slots)][:4 if day == "soonest" else 6]}))
        if day == "soonest":
            found.sort(key=lambda pro: pro[0])
        return [pro for _, pro in found]

    def still_open(self, slot_ids: list[int]) -> set[int]:
        """Which of these times nobody has booked and haven't passed."""
        if not slot_ids:
            return set()
        marks = ",".join("?" * len(slot_ids))
        with self.base.transaction() as tx:
            rows = tx.all(f"SELECT id, starts_at FROM slots WHERE id IN ({marks}) AND id NOT IN (SELECT slot_id FROM bookings)", tuple(slot_ids))
        return {row["id"] for row in rows if _when(row["starts_at"]) > self.now()}

    def propose(self, conversation_id: int, job: str, slot_id: int) -> dict:
        """Hold a visit until the homeowner says yes. Holding is not booking."""
        with self.base.transaction() as tx:
            chat = tx.one("SELECT emergency FROM conversations WHERE id = ?" + self.base.LOCK_ROW, (conversation_id,))
            if chat["emergency"]:
                raise NotAllowed("This chat is about an emergency, so no visit can be set up in it.")
            if jobs()[job]["trade"] not in BOOKABLE_TRADES:
                raise NotAllowed(f"We can't book {jobs()[job]['trade']} jobs yet, only plumbing.")
            row = tx.one(
                "SELECT s.starts_at, u.name, v.low, v.high FROM slots s JOIN users u ON u.id = s.pro_id "
                "JOIN pros p ON p.user_id = s.pro_id JOIN services v ON v.pro_id = s.pro_id AND v.job = ? "
                "WHERE s.id = ? AND p.world_id = ? AND s.id NOT IN (SELECT slot_id FROM bookings)", (job, slot_id, self.world))
            if not row or _when(row["starts_at"]) <= self.now():
                raise NotAllowed("That time isn't open for this job. Call find_pros again.")
            tx.run("UPDATE proposals SET status = 'replaced' WHERE conversation_id = ? AND job = ? AND status = 'waiting'",
                   (conversation_id, job))
            proposal = tx.one(
                "INSERT INTO proposals (conversation_id, job, slot_id, low, high, expires_at) VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                (conversation_id, job, slot_id, row["low"], row["high"], self.now() + timedelta(minutes=HOLD_MINUTES)))["id"]
        return {"proposal_id": proposal, "pro": row["name"], "job": jobs()[job]["label"], "posted_price": f"${row['low']} to ${row['high']}",
                "starts": _nice(_when(row["starts_at"]))}

    # What only the homeowner's Confirm button may do. This is never an agent tool.

    def confirm(self, proposal_id: int, homeowner_id: int) -> int:
        """Book a held visit. homeowner_id comes from the signed-in session, never from chat text."""
        try:
            with self.base.transaction() as tx:  # every change here happens, or none does
                # The chat is locked first, here and in propose(), so the two can't wait for each other forever.
                tx.one("SELECT id FROM conversations WHERE id = (SELECT conversation_id FROM proposals WHERE id = ?)" + self.base.LOCK_ROW,
                       (proposal_id,))
                row = tx.one("SELECT p.*, c.homeowner_id FROM proposals p JOIN conversations c ON c.id = p.conversation_id WHERE p.id = ?",
                             (proposal_id,))
                if not row or row["homeowner_id"] != homeowner_id:
                    raise NotAllowed("No visit like that is waiting for you.")
                if row["status"] != "waiting":
                    raise NotAllowed("That visit isn't waiting any more.")
                if _when(row["expires_at"]) <= self.now():
                    raise NotAllowed("That hold ran out. Ask for a new time.")
                booking = tx.one("INSERT INTO bookings (proposal_id, slot_id, homeowner_id, booked_at) VALUES (?, ?, ?, ?) RETURNING id",
                                 (proposal_id, row["slot_id"], homeowner_id, self.now()))["id"]
                tx.run("UPDATE proposals SET status = 'booked' WHERE id = ?", (proposal_id,))
        except self.base.Clash as exc:  # the database's own UNIQUE rule, which holds however many people tap at once
            raise NotAllowed("Someone else just took that time. Pick another one.") from exc
        return booking

    def waiting(self, conversation_id: int) -> list[str]:
        """The trade of each visit still waiting for a yes in this chat."""
        with self.base.transaction() as tx:
            rows = tx.all("SELECT job FROM proposals WHERE conversation_id = ? AND status = 'waiting' ORDER BY id", (conversation_id,))
        return [jobs()[r["job"]]["trade"] for r in rows]

    def visits(self, conversation_id: int) -> list[dict]:
        """Held and booked visits in this chat, with what the homeowner needs to decide."""
        with self.base.transaction() as tx:
            rows = tx.all(
                "SELECT p.id, p.job, p.low, p.high, p.status, s.starts_at, u.name, r.rating FROM proposals p "
                "JOIN slots s ON s.id = p.slot_id JOIN users u ON u.id = s.pro_id JOIN pros r ON r.user_id = s.pro_id "
                "WHERE p.conversation_id = ? AND p.status != 'replaced' AND (p.status = 'booked' OR p.expires_at > ?) ORDER BY p.id",
                (conversation_id, self.now()))
        return [{"id": r["id"], "pro": r["name"], "rating": r["rating"], "job": jobs()[r["job"]]["label"], "low": r["low"], "high": r["high"],
                 "starts": _nice(_when(r["starts_at"])), "status": r["status"]} for r in rows]

    def booking_count(self) -> int:
        with self.base.transaction() as tx:
            return tx.one("SELECT count(*) AS n FROM bookings b JOIN slots s ON s.id = b.slot_id JOIN pros p ON p.user_id = s.pro_id "
                          "WHERE p.world_id = ?", (self.world,))["n"]


def _add_user(tx: Tx, role: str, name: str) -> int:
    return tx.one("INSERT INTO users (role, name) VALUES (?, ?) RETURNING id", (role, name))["id"]


def _when(stored: str | datetime) -> datetime:
    """SQLite keeps a time as text and PostgreSQL as a real time. Either way, this is the clock in Houston."""
    return (datetime.fromisoformat(stored) if isinstance(stored, str) else stored).astimezone(HOUSTON)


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
