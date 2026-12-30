"""The $1 a day cap, tested against a stand-in for Claude that charges like the real one. Nothing here costs money."""
import json
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Block

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.demo_ai import CALLS_EACH, NAME, DemoAI
from app.practice import PracticeModel
from app.store import HOUSTON, Store
from tests.test_api import begin, say

DOLLAR = 1_000_000


class FakeClaude:
    """One Claude account. It outlives any one server, and it adds up what it would really charge."""

    def __init__(self, output=8000):
        self.messages, self.files, self.lock = self, self, threading.Lock()
        self.now, self.saved, self.charged, self.asked, self.output = datetime(2026, 12, 30, 9, tzinfo=HOUSTON), [], 0.0, 0, output
        self.fail, self.files_fail, self.hide = None, False, False

    def create(self, model, messages, system, tools, max_tokens, **_):
        if self.fail:
            raise self.fail
        read = len(json.dumps([system, tools])) // 3
        with self.lock:
            self.asked += 1
            self.charged += (read * 0.125 + self.output * 0.5) * 1.1  # an account set to the US only, the dearest case
        usage = Block(input_tokens=0, output_tokens=self.output, cache_read_input_tokens=0, cache_creation_input_tokens=read)
        return Block(content=[Block(type="text", text="Hi from Claude")], stop_reason="end_turn", model=model, usage=usage)

    def upload(self, file, expires_in_seconds):
        if self.files_fail:
            raise ConnectionError
        made = Block(id=f"file_{len(self.saved)}", filename=file[0], created_at=self.now.astimezone(timezone.utc))
        with self.lock:
            self.saved.append(made)
        return made

    def list(self, limit):
        if self.files_fail:
            raise ConnectionError
        return [] if self.hide else list(reversed(self.saved))


def server(claude):
    """A freshly started server. Nothing is left over from the one before."""
    now = lambda: claude.now  # noqa: E731
    return create_app(PracticeModel(now=now), PracticeModel.name, Store(now=now), practice=True, demo=True, demo_ai=DemoAI(claude, now))


def visit(app, who, message="My toilet keeps running"):
    web = TestClient(app, headers={"cf-connecting-ip": str(who)})
    chat = web.post("/api/conversations").json()["conversation_id"]
    return web, chat, say(web, chat, message).json()


def test_real_until_the_dollar_is_gone_then_scripted_until_the_next_day():
    claude = FakeClaude()
    app = server(claude)
    answers = [visit(app, i)[2] for i in range(400)]
    real = [a for a in answers if not a["scripted"]]
    assert real[0]["reply"] == "Hi from Claude" and 0.9 * DOLLAR < claude.charged <= DOLLAR
    assert answers[-1]["scripted"] and answers[-1]["action"] == "quote"
    assert TestClient(app).get("/api/health").json()["practice"] is True

    asked = claude.asked
    claude.now += timedelta(hours=14, minutes=59)  # one minute to midnight in Houston, already the next day in London
    assert visit(app, "late")[2]["scripted"] and claude.asked == asked
    claude.now += timedelta(minutes=2)
    assert TestClient(app).get("/api/health").json()["practice"] is False
    assert not visit(app, "early")[2]["scripted"]


@pytest.mark.parametrize("chats_before_restart", [1, 30])
def test_restarts_do_not_reset_the_dollar(chats_before_restart):
    claude = FakeClaude()
    for _ in range(300 // chats_before_restart):
        app = server(claude)
        for i in range(chats_before_restart):
            visit(app, i)
    assert 0 < claude.charged <= DOLLAR and len([f for f in claude.saved if f.filename == NAME]) <= 50
    assert visit(server(claude), "last")[2]["scripted"]


def test_a_crowd_on_two_servers_at_once_cannot_pass_the_dollar():
    claude = FakeClaude()
    apps = [server(claude), server(claude)]  # the host runs old and new side by side while it swaps them
    go = threading.Barrier(40)

    def person(n):
        go.wait()
        for i in range(12):
            visit(apps[n % 2], f"{n}-{i}")

    people = [threading.Thread(target=person, args=(n,)) for n in range(40)]
    [p.start() for p in people]
    [p.join() for p in people]
    assert 0.8 * DOLLAR < claude.charged <= DOLLAR


def test_nothing_is_spent_when_the_count_cannot_be_trusted():
    for trouble in ("files_fail", "hide"):
        claude = FakeClaude()
        setattr(claude, trouble, True)
        app = server(claude)
        assert visit(app, "a")[2]["scripted"] and claude.asked == 0
        assert TestClient(app).get("/api/health").json()["practice"] is True


def test_when_claude_fails_scripted_answers_take_over_and_the_chat_says_so():
    claude = FakeClaude()
    app = server(claude)
    web, chat, _ = visit(app, "a")
    claude.fail = TimeoutError("secret detail")
    told = say(web, chat, "what about Thursday").json()
    assert told["scripted"] and "real AI has stopped" in told["reply"]
    claude.fail = None
    asked = claude.asked
    assert say(web, chat, "My toilet keeps running").json()["action"] == "quote" and claude.asked == asked

    web, chat, _ = visit(app, "b")
    claude.fail = TimeoutError()
    assert say(web, chat, "I smell gas").json()["action"] == "emergency"  # safety steps come first


def test_one_visitor_cannot_use_up_the_day():
    claude = FakeClaude(output=100)
    app = server(claude)
    answers = [visit(app, "greedy")[2]["scripted"] for _ in range(CALLS_EACH + 5)]
    assert answers.count(False) == CALLS_EACH and answers[-1]
    assert not visit(app, "someone else")[2]["scripted"]


def test_real_claude_needs_both_the_key_and_the_switch(monkeypatch, tmp_path):
    import anthropic

    import app.api as api

    (tmp_path / "index.html").write_text("page")
    monkeypatch.setattr(api, "WEB", tmp_path)
    monkeypatch.setenv("PUBLIC_DEMO", "1")
    made = []
    monkeypatch.setattr(anthropic, "Anthropic", lambda **given: made.append(given) or FakeClaude())
    for key, switch, real in ((None, "1", False), ("made-up", None, False), ("  ", "1", False), ("made-up\n", "1", True)):
        for name, value in (("ANTHROPIC_API_KEY", key), ("DEMO_REAL_AI", switch)):
            monkeypatch.setenv(name, value) if value else monkeypatch.delenv(name, raising=False)
        web, _ = begin(api.from_env())
        assert web.get("/api/health").json() == {"ok": True, "practice": not real, "demo": True}
    assert len(made) == 1 and made[0]["api_key"] == "made-up" and made[0]["max_retries"] == 0
