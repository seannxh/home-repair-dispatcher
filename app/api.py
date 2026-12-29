"""The web server. Start it with: python -m uvicorn app.api:from_env --factory"""
from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import threading
from pathlib import Path
from typing import Any

from fastapi import Cookie, FastAPI, HTTPException, Response
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import Dispatcher
from .contract import Action, EmergencyKind
from .demo_pros import fill
from .prices import jobs
from .store import NotAllowed, Store

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web" / "dist"
SCORES = ROOT / "evals" / "published"  # real runs only, saved by evals/publish.py
MOST_MESSAGES = 30  # in one chat, so a runaway chat can't run up the bill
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


class Chat:
    def __init__(self, dispatcher: Dispatcher, homeowner_id: int):
        self.dispatcher, self.homeowner_id = dispatcher, homeowner_id
        self.count, self.lock = 0, threading.Lock()


def create_app(client: Any, model: str, store: Store, practice: bool = False) -> FastAPI:
    app = FastAPI(title="Home repair dispatcher")
    guests: dict[str, int] = {}  # cookie -> homeowner. Real accounts replace this in a later pull request.
    chats: dict[int, Chat] = {}  # chats live in memory for now, so a restart ends them

    def my_chat(conversation_id: int, guest: str | None) -> Chat:
        chat = chats.get(conversation_id)
        if not chat or guest is None or guests.get(guest) != chat.homeowner_id:
            raise HTTPException(404, "No chat like that is yours.")
        return chat

    @app.post("/api/conversations")
    def start(response: Response, guest: str | None = Cookie(None)) -> dict:
        if guest not in guests:
            guest = secrets.token_urlsafe(32)
            guests[guest] = store.add_user("homeowner", "Guest")
            response.set_cookie("guest", guest, httponly=True, samesite="strict",
                                secure=os.environ.get("COOKIE_SECURE") == "1")
        dispatcher = Dispatcher(client, model, store, guests[guest])
        chats[dispatcher.conversation_id] = Chat(dispatcher, guests[guest])
        return {"conversation_id": dispatcher.conversation_id, "practice": practice}

    def begin(body: ChatIn, guest: str | None) -> Chat:
        """Checks the chat is theirs and free, then takes its lock. Whoever calls this lets the lock go."""
        mine = my_chat(body.conversation_id, guest)
        if not mine.lock.acquire(blocking=False):
            raise HTTPException(409, "I'm still working on your last message.")
        if mine.count >= MOST_MESSAGES:
            mine.lock.release()
            raise HTTPException(429, "This chat is full. Please start a new one.")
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
                       visits=[VisitOut(**v) for v in store.visits(mine.dispatcher.conversation_id)])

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
        if visit_id not in {v["id"] for v in store.visits(conversation_id)}:
            raise HTTPException(409, "That visit isn't waiting any more. Ask for a new time.")
        try:
            store.confirm(visit_id, mine.homeowner_id)
        except NotAllowed as exc:
            raise HTTPException(409, str(exc)) from exc
        visit = next(v for v in store.visits(conversation_id) if v["id"] == visit_id)
        mine.dispatcher.tell_booked(visit)
        return VisitOut(**visit)

    if WEB.exists():
        app.mount("/", StaticFiles(directory=WEB, html=True))
    return app


def from_env() -> FastAPI:
    """With ANTHROPIC_API_KEY set, the real agent answers. Without it, practice mode gives canned answers."""
    store = Store()
    fill(store)
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic

        model = os.environ.get("DISPATCHER_MODEL", "claude-haiku-5-5")
        print(f"Real AI: {model} answers, and each chat costs money.")
        return create_app(anthropic.Anthropic(timeout=60.0), model, store)
    from .practice import PracticeModel

    print("Practice mode: canned answers, not AI. ANTHROPIC_API_KEY isn't set in this terminal.")

    return create_app(PracticeModel(), PracticeModel.name, store, practice=True)
