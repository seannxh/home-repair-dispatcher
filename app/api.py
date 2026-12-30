"""The web server. Start it with: python -m uvicorn app.api:from_env --factory"""
from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Cookie, FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import Dispatcher
from .contract import Action, EmergencyKind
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


class Chat:
    def __init__(self, dispatcher: Dispatcher, homeowner_id: int, guest: str):
        self.dispatcher, self.homeowner_id, self.guest = dispatcher, homeowner_id, guest
        self.store = dispatcher.store
        self.count, self.lock = 0, threading.Lock()
        self.used = time.monotonic()


def made_up_world() -> Store:
    """A fresh database with made-up plumbers and their open times for the coming week."""
    store = Store()
    fill(store)
    return store


def visitor_address(request: Request) -> str:
    """Behind the host's proxy, the visitor's own address is in a header."""
    behind = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return behind or (request.client.host if request.client else "unknown")


def create_app(client: Any, model: str, store: Store, practice: bool = False, demo: bool = False,
               demo_ai: DemoAI | None = None) -> FastAPI:
    """With demo on, every chat gets its own made-up plumbers, so visitors never see each other's bookings.
    With demo_ai too, real Claude answers the demo until the day's budget is gone."""
    app = FastAPI(title="Home repair dispatcher")
    guests: dict[str, int] = {}  # cookie -> homeowner. Real accounts replace this in a later pull request.
    chats: dict[int, Chat] = {}  # chats live in memory for now, so a restart ends them

    def my_chat(conversation_id: int, guest: str | None) -> Chat:
        chat = chats.get(conversation_id)
        if not chat or guest is None or not secrets.compare_digest(guest.encode(), chat.guest.encode()):
            raise HTTPException(404, "No chat like that is yours.")
        chat.used = time.monotonic()
        return chat

    def tidy() -> None:
        """The public demo forgets old chats. Nothing in them is written anywhere."""
        if demo:
            oldest_first = sorted(list(chats.items()), key=lambda item: item[1].used)
            too_many = len(oldest_first) - MOST_DEMO_CHATS + 1
            for i, (number, chat) in enumerate(oldest_first):
                if i < too_many or time.monotonic() - chat.used > DEMO_MINUTES * 60:
                    chats.pop(number, None)
            still = {chat.guest for chat in list(chats.values())}
            for guest in [g for g in list(guests) if g not in still]:
                guests.pop(guest, None)

    @app.get("/api/health")
    def health() -> dict:
        """For the host's health check, and tells the page which mode it's in before anyone types."""
        tidy()
        return {"ok": True, "practice": practice and not (demo_ai and demo_ai.on), "demo": demo}

    @app.post("/api/conversations")
    def start(request: Request, response: Response, guest: str | None = Cookie(None)) -> dict:
        tidy()
        world = made_up_world() if demo else store
        if guest not in guests:
            guest = secrets.token_urlsafe(32)
            guests[guest] = 0 if demo else store.add_user("homeowner", "Guest")
            response.set_cookie("guest", guest, httponly=True, samesite="strict",
                                secure=os.environ.get("COOKIE_SECURE") == "1")
        homeowner = world.add_user("homeowner", "Guest") if demo else guests[guest]
        dispatcher = (Dispatcher(demo_ai.for_chat(visitor_address(request)), MODEL, world, homeowner) if demo_ai
                      else Dispatcher(client, model, world, homeowner))
        number = secrets.randbelow(2**48) if demo else dispatcher.conversation_id  # each demo database counts from 1
        chats[number] = Chat(dispatcher, homeowner, guest)
        return {"conversation_id": number, "practice": practice}

    def begin(body: ChatIn, guest: str | None) -> Chat:
        """Checks the chat is theirs and free, then takes its lock. Whoever calls this lets the lock go."""
        mine = my_chat(body.conversation_id, guest)
        if not mine.lock.acquire(blocking=False):
            raise HTTPException(409, "I'm still working on your last message.")
        if mine.count >= MOST_MESSAGES:
            mine.lock.release()
            raise HTTPException(429, "This chat is full. Reload the page to start a new one.")
        mine.count += 1
        return mine

    def answer(mine: Chat, message: str) -> ChatOut:
        try:
            turn = mine.dispatcher.say(message)
        except Exception as exc:
            log.exception("the agent failed")  # details stay in our log
            raise HTTPException(502, NO_ANSWER) from exc
        prices = [PriceOut(job=jobs()[p.job]["label"], trade=p.trade, low=p.price_low, high=p.price_high)
                  for p in turn.problems] if turn.action == "quote" else []
        return ChatOut(action=turn.action, reply=turn.reply, emergency=turn.emergency_kind, prices=prices,
                       times=[TimesOut(pro=p["name"], rating=p["rating"], price=p["posted_price"],
                                       starts=[s["starts"] for s in p["open"]]) for p in mine.dispatcher.box.offered] if turn.action == "pick_time" else [],
                       visits=[VisitOut(**v) for v in mine.store.visits(mine.dispatcher.conversation_id)],
                       scripted=practice and not getattr(mine.dispatcher.client, "real", False))

    @app.post("/api/chat")
    def chat(body: ChatIn, guest: str | None = Cookie(None)) -> ChatOut:
        mine = begin(body, guest)
        try:
            return answer(mine, body.message)
        finally:
            mine.lock.release()

    @app.post("/api/chat/stream")
    def chat_with_steps(body: ChatIn, guest: str | None = Cookie(None)) -> StreamingResponse:
        """The same answer, but each step is sent the moment it happens. One JSON object per line."""
        mine = begin(body, guest)
        lines: queue.Queue = queue.Queue()

        def work() -> None:
            mine.dispatcher.on_step = lambda step: lines.put({"step": step})
            try:
                lines.put({"answer": answer(mine, body.message).model_dump()})
            except HTTPException as exc:
                lines.put({"error": exc.detail})
            finally:
                mine.lock.release()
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
        mine = my_chat(conversation_id, guest)
        chat = mine.dispatcher.conversation_id
        if visit_id not in {v["id"] for v in mine.store.visits(chat)}:
            raise HTTPException(409, "That visit isn't waiting any more. Ask for a new time.")
        try:
            mine.store.confirm(visit_id, mine.homeowner_id)
        except NotAllowed as exc:
            raise HTTPException(409, str(exc)) from exc
        visit = next(v for v in mine.store.visits(chat) if v["id"] == visit_id)
        mine.dispatcher.tell_booked(visit)
        return VisitOut(**visit)

    if WEB.exists():
        app.mount("/", StaticFiles(directory=WEB, html=True))
    return app


def from_env() -> FastAPI:
    """With ANTHROPIC_API_KEY set, the real agent answers. Without it, practice mode gives canned answers.
    PUBLIC_DEMO=1 gives canned answers, key or no key, because anyone on the internet can press Send.
    PUBLIC_DEMO=1 with DEMO_REAL_AI=1 and a key lets real Claude answer, for at most $1 a day."""
    from .practice import PracticeModel

    store = made_up_world()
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
        return create_app(PracticeModel(now=store.now), PracticeModel.name, store, practice=True, demo=True, demo_ai=ai)
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic

        model = os.environ.get("DISPATCHER_MODEL", "claude-haiku-5-5")
        print(f"Real AI: {model} answers, and each chat costs money.")
        return create_app(anthropic.Anthropic(timeout=60.0), model, store)
    print("Practice mode: canned answers, not AI. ANTHROPIC_API_KEY isn't set in this terminal.")

    return create_app(PracticeModel(now=store.now), PracticeModel.name, store, practice=True)
