"""The web server. Start it with: python -m uvicorn app.api:from_env --factory"""
from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import Cookie, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import Dispatcher
from .chats import KEEP_DAYS, Chat, Refused, SavedChats, busy, full, gone
from .contract import Action, EmergencyKind
from .db import Postgres
from .demo_ai import MODEL, DemoAI
from .demo_pros import fill
from .prices import jobs
from .store import NotAllowed, Store

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web" / "dist"
SCORES = ROOT / "evals" / "published"  # real runs only, saved by evals/publish.py
MOST_MESSAGES = 30  # in one chat, so a runaway chat can't run up the bill
MOST_DEMO_CHATS = 200  # the public demo keeps no more than this many chats at once
DEMO_MINUTES = 30  # and forgets a chat nobody has used for this long
NO_ANSWER = "I can't answer right now. Please try again in a minute."


class ChatIn(BaseModel):
    conversation_id: int
    message: str = Field(min_length=1, max_length=2000)


class PriceOut(BaseModel):
    job: str
    trade: str
    low: int
    high: int


class VisitOut(BaseModel):
    id: int
    pro: str
    rating: float
    job: str
    low: int
    high: int
    starts: str
    status: str


class TimesOut(BaseModel):
    pro: str
    rating: float
    price: str
    starts: list[str]


class ChatOut(BaseModel):
    action: Action
    reply: str
    emergency: EmergencyKind | None
    prices: list[PriceOut]
    times: list[TimesOut]
    visits: list[VisitOut]
    scripted: bool  # a canned answer, not AI


def made_up_world() -> Store:
    """A fresh database with made-up plumbers and their open times for the coming week."""
    store = Store()
    fill(store)
    return store


def visitor_address(request: Request) -> str:
    """Behind the host's proxy, the visitor's own address is in a header."""
    behind = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return behind or (request.client.host if request.client else "unknown")


class MemoryChats:
    """Chats in this server's memory, so a restart ends them. The same calls as SavedChats."""

    def __init__(self, store: Store, make: Callable[..., Dispatcher], demo: bool):
        self.store, self.make, self.demo = store, make, demo
        self.guests: dict[str, int] = {}  # cookie -> homeowner. Real accounts replace this in a later pull request.
        self.chats: dict[int, HeldChat] = {}

    def start(self, guest: str | None, address: str) -> tuple[int, str | None]:
        self.tidy()
        world, cookie = made_up_world() if self.demo else self.store, None
        if guest not in self.guests:
            guest = cookie = secrets.token_urlsafe(32)
            self.guests[guest] = 0 if self.demo else self.store.add_user("homeowner", "Guest")
        homeowner = world.add_user("homeowner", "Guest") if self.demo else self.guests[guest]
        dispatcher = self.make(world, homeowner, address)
        number = secrets.randbelow(2**48) if self.demo else dispatcher.conversation_id  # each demo database counts from 1
        self.chats[number] = HeldChat(dispatcher, homeowner, guest)
        return number, cookie

    def find(self, number: int, guest: str | None) -> HeldChat:
        chat = self.chats.get(number)
        if not chat or guest is None or not secrets.compare_digest(guest.encode(), chat.guest.encode()):
            raise gone()
        chat.used = time.monotonic()
        return chat

    def take(self, number: int, guest: str | None, address: str) -> HeldChat:
        """Checks the chat is theirs and free, then takes its lock. done() lets it go."""
        mine = self.find(number, guest)
        if not mine.lock.acquire(blocking=False):
            raise busy()
        if mine.count >= MOST_MESSAGES:
            mine.lock.release()
            raise full()
        mine.count += 1
        return mine

    def done(self, chat: HeldChat, worked: bool) -> None:
        chat.lock.release()

    def booked(self, chat: HeldChat, visit: dict) -> None:
        chat.dispatcher.tell_booked(visit)

    def tidy(self, at_most_every: float = 0) -> None:
        """The public demo forgets old chats. Nothing in them is written anywhere."""
        if not self.demo:
            return
        oldest_first = sorted(list(self.chats.items()), key=lambda item: item[1].used)
        too_many = len(oldest_first) - MOST_DEMO_CHATS + 1
        for i, (number, chat) in enumerate(oldest_first):
            if i < too_many or time.monotonic() - chat.used > DEMO_MINUTES * 60:
                self.chats.pop(number, None)
        still = {chat.guest for chat in list(self.chats.values())}
        for guest in [g for g in list(self.guests) if g not in still]:
            self.guests.pop(guest, None)


class HeldChat(Chat):
    def __init__(self, dispatcher: Dispatcher, homeowner_id: int, guest: str):
        super().__init__(dispatcher.store, homeowner_id, dispatcher.conversation_id, dispatcher)
        self.guest, self.count, self.lock, self.used = guest, 0, threading.Lock(), time.monotonic()


def create_app(client: Any, model: str, store: Store | None, practice: bool = False, demo: bool = False,
               demo_ai: DemoAI | None = None, base: Postgres | None = None) -> FastAPI:
    """With demo on, every chat gets its own made-up plumbers, so visitors never see each other's bookings.
    With demo_ai too, real Claude answers the demo until the day's budget is gone.
    With base, chats and bookings are saved there and outlast a restart. Without it, they live in memory."""
    def make(world: Store, homeowner: int, address: str, conversation_id: int | None = None) -> Dispatcher:
        if demo_ai:
            return Dispatcher(demo_ai.for_chat(address), MODEL, world, homeowner, conversation_id=conversation_id)
        return Dispatcher(client, model, world, homeowner, conversation_id=conversation_id)

    @asynccontextmanager
    async def running(_: FastAPI):
        yield
        if base:
            base.close()

    app = FastAPI(title="Home repair dispatcher", lifespan=running)
    if base:
        chats = SavedChats(base, make, keep=timedelta(minutes=DEMO_MINUTES) if demo else timedelta(days=KEEP_DAYS), most_messages=MOST_MESSAGES,
                           own_world=demo, most_chats=MOST_DEMO_CHATS if demo else None, now=store.now if store else None)
    else:
        chats = MemoryChats(store, make, demo)

    @app.exception_handler(Refused)
    def refuse(_: Request, exc: Refused) -> JSONResponse:
        return JSONResponse({"detail": exc.words}, exc.status)

    if base:
        @app.exception_handler(base.Down)
        def database_down(_: Request, exc: Exception) -> JSONResponse:
            log.error("the database can't be reached: %s", type(exc).__name__)
            return JSONResponse({"detail": NO_ANSWER}, 503)

    @app.get("/api/health")
    def health() -> dict:
        """For the host's health check, and tells the page which mode it's in before anyone types."""
        chats.tidy(at_most_every=60)
        return {"ok": True, "practice": practice and not (demo_ai and demo_ai.on), "demo": demo, **({"saves_chats": True} if base else {})}

    @app.post("/api/conversations")
    def start(request: Request, response: Response, guest: str | None = Cookie(None)) -> dict:
        number, cookie = chats.start(guest, visitor_address(request))
        if cookie:
            response.set_cookie("guest", cookie, httponly=True, samesite="strict", secure=os.environ.get("COOKIE_SECURE") == "1")
        return {"conversation_id": number, "practice": practice}

    def answer(mine: Chat, message: str) -> ChatOut:
        """Answers, then lets the chat go. A saved chat is saved before the homeowner sees the answer."""
        worked = False
        try:
            turn = mine.dispatcher.say(message)
            prices = [PriceOut(job=jobs()[p.job]["label"], trade=p.trade, low=p.price_low, high=p.price_high)
                      for p in turn.problems] if turn.action == "quote" else []
            out = ChatOut(action=turn.action, reply=turn.reply, emergency=turn.emergency_kind, prices=prices,
                          times=[TimesOut(pro=p["name"], rating=p["rating"], price=p["posted_price"],
                                          starts=[s["starts"] for s in p["open"]]) for p in mine.dispatcher.box.offered] if turn.action == "pick_time" else [],
                          visits=[VisitOut(**v) for v in mine.store.visits(mine.conversation_id)],
                          scripted=practice and not getattr(mine.dispatcher.client, "real", False))
            chats.done(mine, worked=True)
            worked = True
            return out
        except Exception as exc:
            log.exception("the agent failed")  # details stay in our log
            raise HTTPException(502, NO_ANSWER) from exc
        finally:
            if not worked:
                chats.done(mine, worked=False)

    @app.post("/api/chat")
    def chat(body: ChatIn, request: Request, guest: str | None = Cookie(None)) -> ChatOut:
        return answer(chats.take(body.conversation_id, guest, visitor_address(request)), body.message)

    @app.post("/api/chat/stream")
    def chat_with_steps(body: ChatIn, request: Request, guest: str | None = Cookie(None)) -> StreamingResponse:
        """The same answer, but each step is sent the moment it happens. One JSON object per line."""
        mine = chats.take(body.conversation_id, guest, visitor_address(request))
        lines: queue.Queue = queue.Queue()

        def work() -> None:
            mine.dispatcher.on_step = lambda step: lines.put({"step": step})
            try:
                lines.put({"answer": answer(mine, body.message).model_dump()})
            except HTTPException as exc:
                lines.put({"error": exc.detail})
            except Exception:
                log.exception("the chat couldn't be let go")
                lines.put({"error": NO_ANSWER})
            finally:
                lines.put(None)  # nothing more is coming

        threading.Thread(target=work, daemon=True).start()
        return StreamingResponse((json.dumps(line) + "\n" for line in iter(lines.get, None)), media_type="application/x-ndjson")

    @app.get("/api/scores")
    def scores() -> list[dict]:
        """Saved results of real eval runs, newest first."""
        return [json.loads(f.read_text()) for f in sorted(SCORES.glob("*.json"), reverse=True)]

    @app.post("/api/conversations/{conversation_id}/visits/{visit_id}/confirm")
    def confirm(conversation_id: int, visit_id: int, guest: str | None = Cookie(None)) -> VisitOut:
        """The homeowner's yes. The agent has no way to call this."""
        mine = chats.find(conversation_id, guest)
        if visit_id not in {v["id"] for v in mine.store.visits(mine.conversation_id)}:
            raise HTTPException(409, "That visit isn't waiting any more. Ask for a new time.")
        try:
            mine.store.confirm(visit_id, mine.homeowner_id)
        except NotAllowed as exc:
            raise HTTPException(409, str(exc)) from exc
        visit = next(v for v in mine.store.visits(mine.conversation_id) if v["id"] == visit_id)
        chats.booked(mine, visit)
        return VisitOut(**visit)

    if WEB.exists():
        app.mount("/", StaticFiles(directory=WEB, html=True))
    return app


def from_env() -> FastAPI:
    """With ANTHROPIC_API_KEY set, the real agent answers. Without it, practice mode gives canned answers.
    PUBLIC_DEMO=1 gives canned answers, key or no key, because anyone on the internet can press Send.
    PUBLIC_DEMO=1 with DEMO_REAL_AI=1 and a key lets real Claude answer, for at most $1 a day.
    DATABASE_URL, in any mode, saves chats and bookings in PostgreSQL, so a restart doesn't lose them."""
    from .practice import PracticeModel

    store = made_up_world()
    url = os.environ.get("DATABASE_URL", "").strip()
    base = Postgres(url) if url else None
    if base:
        print("Chats and bookings are saved in PostgreSQL.")
    if os.environ.get("PUBLIC_DEMO"):
        if not WEB.exists():
            raise RuntimeError("Build the page first: cd web && npm ci && npm run build")
        key, ai = os.environ.get("ANTHROPIC_API_KEY", "").strip(), None
        if key and os.environ.get("DEMO_REAL_AI") == "1":
            import anthropic

            # No retries: a retry could be charged without being counted.
            ai = DemoAI(anthropic.Anthropic(api_key=key, timeout=30.0, max_retries=0))
            print(f"Public demo: {MODEL} answers for at most $1 a day, then canned answers.")
        else:
            print("Public demo: canned answers only. Any Claude key is ignored.")
        return create_app(PracticeModel(now=store.now), PracticeModel.name, store, practice=True, demo=True, demo_ai=ai, base=base)
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic

        model = os.environ.get("DISPATCHER_MODEL", "claude-haiku-5-5")
        print(f"Real AI: {model} answers, and each chat costs money.")
        return create_app(anthropic.Anthropic(timeout=60.0), model, store, base=base)
    print("Practice mode: canned answers, not AI. ANTHROPIC_API_KEY isn't set in this terminal.")

    return create_app(PracticeModel(now=store.now), PracticeModel.name, store, practice=True, base=base)
