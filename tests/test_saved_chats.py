"""Chats and bookings in a real PostgreSQL. test_api.py also runs its own tests on it."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from app import api
from app.agent import ForEvals
from app.api import create_app
from app.chats import _plain
from app.db import Postgres
from app.demo_pros import fill
from app.practice import PracticeModel
from app.store import NotAllowed, Store
from tests.test_agent import MODEL, StandIn, booking_steps, call, text
from tests.test_api import begin, confirm, say

TABLES = ("worlds", "users", "pros", "services", "slots", "conversations", "messages", "proposals", "bookings")


@pytest.fixture
def clock():
    return NS(now=ForEvals.NOW)


def server(base, clock, client=None, demo=False):
    """A server that has just started. Two of these on one database are two servers, or one before and after a restart."""
    store = Store(now=lambda: clock.now)
    if not base:
        fill(store)
    client = client or PracticeModel(now=lambda: clock.now)
    return create_app(client, getattr(client, "name", MODEL), store, practice=True, demo=demo, base=base)


def same_visitor(web, app):
    """The same browser, talking to another server."""
    other = TestClient(app)
    other.cookies.update(web.cookies)
    return other


def rows(base, table):
    with base.transaction() as tx:
        return tx.one(f"SELECT count(*) AS n FROM {table}")["n"]


CHATS = [
    ["My toilet keeps running", "Book someone", "Thursday", "10 AM", "Sample Pipe Co", "CONFIRM", "thanks"],
    ["Kitchen sink is clogged", "earliest possible please", "Monday at 10 AM with Bayou Test Plumbing", "CONFIRM"],
    ["AC is blowing warm air", "yes, tomorrow", "my toilet runs too", "yes"],
    ["I smell gas", "book a plumber"],
    ["my roof is purple", "toilet runs", "Thursday at 9 AM", "1 PM with Example Drain Pros"],
]


@pytest.mark.parametrize("demo", [False, True], ids=["app", "public demo"])
@pytest.mark.parametrize("lines", CHATS, ids=lambda lines: lines[0])
def test_a_restart_before_every_message_changes_nothing(postgres, clock, lines, demo):
    def play(next_app):
        web, chat = begin(next_app())
        seen = []
        for line in lines:
            web = same_visitor(web, next_app())
            answer = confirm(web, chat, seen[-1]["visits"][0]["id"]) if line == "CONFIRM" else say(web, chat, line)
            assert answer.status_code == 200, answer.text
            seen.append(answer.json())
        return json.loads(json.dumps(seen), object_hook=lambda o: {k: v for k, v in o.items() if k != "id"})

    never_restarted = server(None, clock)
    assert play(lambda: server(postgres, clock, demo=demo)) == play(lambda: never_restarted)


def test_the_model_gets_back_exactly_what_it_wrote(postgres, clock):
    from anthropic.types import Message

    wrote = [{"type": "thinking", "thinking": "", "signature": "z9=="}, {"type": "text", "text": "Hi\u0000 \U0001f6b0", "citations": None},
             {"type": "tool_use", "id": "t1", "name": "not_home_repair", "input": {"topic": "b"}, "caller": {"type": "direct"}}]
    real = Message.model_validate({"id": "m", "type": "message", "role": "assistant", "model": MODEL, "stop_reason": "tool_use", "stop_sequence": None,
                                   "content": wrote, "usage": {"input_tokens": 1, "output_tokens": 1}})
    model = StandIn(real.content, [text("That isn't something I can do.")], [text("Still no.")])
    web, chat = begin(server(postgres, clock, model))
    say(web, chat, "Write me a poem")
    before = [{**m, "content": _plain(m["content"])} for m in model.seen[-1]]
    assert say(same_visitor(web, server(postgres, clock, model)), chat, "please").json()["reply"] == "Still no."
    after = model.seen[-1]
    assert json.dumps(after[:len(before)]) == json.dumps(before)  # the same text to the letter, key order included
    assert json.dumps(after[2]["content"]) == json.dumps(_plain(real.content))


def test_the_agent_hears_about_a_tap_once_even_after_a_restart(postgres, clock):
    model = StandIn(*booking_steps("toilet_repair"), [text("See you then.")], [text("Bye.")])
    web, chat = begin(server(postgres, clock, model))
    visit = say(web, chat, "Toilet runs, Thursday at 10 AM with Bayou").json()["visits"][0]["id"]
    assert confirm(web, chat, visit).json()["status"] == "booked"
    web = same_visitor(web, server(postgres, clock, model))
    say(web, chat, "great")
    say(web, chat, "bye")
    told = [m for m in model.seen[-1] if m["role"] == "system" and "tapped Confirm" in m["content"]]
    assert len(told) == 1 and "Bayou Test Plumbing" in told[0]["content"]


class Slow:
    """A model that waits until the test lets it go."""

    def __init__(self):
        self.messages, self.asked, self.go = self, threading.Semaphore(0), threading.Event()

    def create(self, **_):
        self.asked.release()
        assert self.go.wait(20)
        usage = NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return NS(content=[text("slow answer")], stop_reason="end_turn", model=MODEL, usage=usage)


def test_two_servers_never_answer_in_one_chat_at_once(postgres, clock):
    slow = Slow()
    web, chat = begin(server(postgres, clock, slow))
    other = same_visitor(web, server(postgres, clock))
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(say, web, chat, "hello")
        assert slow.asked.acquire(timeout=20)
        assert say(other, chat, "are you there").status_code == 409
        slow.go.set()
        assert first.result().json()["reply"] == "slow answer"
    assert say(other, chat, "toilet runs").json()["action"] == "quote"


def test_a_crashed_server_loses_its_chat_after_a_while_and_cannot_save_over_the_next_one(postgres, clock):
    slow = Slow()
    web, chat = begin(server(postgres, clock, slow))
    other = same_visitor(web, server(postgres, clock))
    with ThreadPoolExecutor(1) as pool:
        stuck = pool.submit(say, web, chat, "hello")
        assert slow.asked.acquire(timeout=20)
        clock.now += timedelta(minutes=5)
        assert say(other, chat, "toilet runs").json()["action"] == "quote"
        slow.go.set()
        assert stuck.result().status_code == 502
    with postgres.transaction() as tx:
        said = [m["content"] for m in tx.all("SELECT content FROM messages WHERE role = 'user' ORDER BY n") if isinstance(m["content"], str)]
    assert said == ["toilet runs"]
    assert say(other, chat, "Thursday").json()["action"] == "pick_time"


def test_people_waiting_on_the_model_hold_no_database_connection(postgres_url, clock):
    base = Postgres(postgres_url, size=2)
    try:
        slow = Slow()
        app = server(base, clock, slow)
        waiting = [begin(app) for _ in range(8)]
        with ThreadPoolExecutor(8) as pool:
            answers = [pool.submit(say, web, chat, "hello") for web, chat in waiting]
            assert all(slow.asked.acquire(timeout=20) for _ in waiting)
            assert begin(app)[1]  # somebody new still gets in
            slow.go.set()
            assert [a.result().status_code for a in answers] == [200] * 8
    finally:
        base.close()


def test_a_lock_on_one_chat_does_not_hold_up_another(postgres, clock):
    app = server(postgres, clock)
    (_, first), (web, second) = begin(app), begin(app)
    with postgres.transaction() as tx:
        tx.one("SELECT id FROM conversations WHERE id = ? FOR UPDATE", (first,))
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(say, web, second, "toilet runs, Thursday at 10 AM with Bayou Test Plumbing").result(timeout=10).status_code == 200


def test_a_failed_answer_leaves_the_chat_as_it_was(postgres, clock):
    def broken(_):
        raise RuntimeError("secret detail")

    web, chat = begin(server(postgres, clock, StandIn([text("Which room?")], broken)))
    say(web, chat, "a light flickers")
    before = rows(postgres, "messages")
    answer = say(web, chat, "the kitchen")
    assert answer.status_code == 502 and "secret" not in answer.text
    assert rows(postgres, "messages") == before
    assert say(same_visitor(web, server(postgres, clock)), chat, "toilet runs").json()["action"] == "quote"


def test_the_database_itself_refuses_two_bookings_for_one_time_and_a_wide_range(postgres, clock):
    server(postgres, clock)
    store = Store(base=postgres, world=1, now=lambda: clock.now)
    slot = clock.now + timedelta(days=1)
    pro = store.add_pro("Test Pro", "plumbing", 4.0, {"toilet_repair": (150, 250)}, [slot])
    with pytest.raises(postgres.Clash):
        store.add_pro("Wide Pro", "plumbing", 4.0, {"toilet_repair": (150, 300)}, [])
    held = []
    for n in range(2):
        homeowner = store.add_user("homeowner", f"Person {n}")
        chat = store.start_conversation(homeowner)
        open_slot = next(p for p in store.find_pros("toilet_repair", "any", "any") if p["name"] == "Test Pro")["open"][0]["slot_id"]
        held.append((store.propose(chat, "toilet_repair", open_slot)["proposal_id"], homeowner))
    store.confirm(*held[0])
    with pytest.raises(NotAllowed, match="just took"):
        store.confirm(*held[1])
    with pytest.raises(NotAllowed, match="isn't waiting"):
        store.confirm(*held[0])
    assert store.booking_count() == 1 and pro


def test_one_person_tapping_confirm_sixteen_times_books_once(postgres, clock):
    app = server(postgres, clock)
    web, chat = begin(app)
    visit = say(web, chat, "toilet runs, Thursday at 10 AM with Bayou Test Plumbing").json()["visits"] or say(
        web, chat, "Thursday at 10 AM with Bayou Test Plumbing").json()["visits"]
    with ThreadPoolExecutor(16) as pool:
        codes = list(pool.map(lambda _: confirm(web, chat, visit[0]["id"]).status_code, range(16)))
    assert sorted(codes) == [200] + [409] * 15 and rows(postgres, "bookings") == 1


def test_a_demo_chat_and_everything_in_it_is_deleted_after_half_an_hour(postgres, clock):
    app = server(postgres, clock, demo=True)
    web, chat = begin(app)
    say(web, chat, "toilet runs")
    visit = say(web, chat, "Thursday at 10 AM with Bayou Test Plumbing").json()["visits"][0]["id"]
    assert confirm(web, chat, visit).status_code == 200
    assert all(rows(postgres, table) for table in TABLES)
    clock.now += timedelta(minutes=29)
    assert say(web, chat, "thanks").status_code == 200  # each message starts the half hour again
    clock.now += timedelta(minutes=31)
    assert say(web, chat, "hello").status_code == 404 and confirm(web, chat, visit).status_code == 404  # closed at once
    server(postgres, clock, demo=True)  # and deleted by the next tidy-up, here because a server starts
    assert {table: rows(postgres, table) for table in TABLES} == dict.fromkeys(TABLES, 0)


def test_an_old_chat_is_deleted_but_its_booked_visit_stays(postgres, clock):
    app = server(postgres, clock)
    web, chat = begin(app)
    say(web, chat, "toilet runs")
    visit = say(web, chat, "Thursday at 10 AM with Bayou Test Plumbing").json()["visits"][0]["id"]
    confirm(web, chat, visit)
    begin(app)  # somebody who never booked
    clock.now += timedelta(days=31)
    server(postgres, clock)
    assert rows(postgres, "conversations") == rows(postgres, "messages") == 0
    assert rows(postgres, "bookings") == rows(postgres, "proposals") == 1
    with postgres.transaction() as tx:
        assert tx.one("SELECT count(*) AS n FROM users WHERE role = 'homeowner'")["n"] == 1
    web, chat = begin(server(postgres, clock))  # the shared plumbers have open times again
    say(web, chat, "toilet runs")
    assert len(say(web, chat, "soonest please").json()["times"]) == 3 and rows(postgres, "pros") == 3


def test_the_demo_keeps_no_more_than_its_most_chats(postgres, clock, monkeypatch):
    monkeypatch.setattr(api, "MOST_DEMO_CHATS", 2)
    app = server(postgres, clock, demo=True)
    chats = []
    for _ in range(3):
        chats.append(begin(app))
        clock.now += timedelta(seconds=1)
    assert [say(web, chat, "hi").status_code for web, chat in chats] == [404, 200, 200]


def test_a_chat_that_ran_out_of_real_ai_stays_scripted_after_a_restart(postgres, clock):
    from app.demo_ai import DemoAI
    from tests.test_demo_ai import FakeClaude

    def demo():
        now = lambda: clock.now  # noqa: E731
        return create_app(PracticeModel(now=now), PracticeModel.name, Store(now=now), practice=True, demo=True, demo_ai=DemoAI(claude, now), base=postgres)

    claude = FakeClaude()
    claude.now = clock.now
    web, chat = begin(demo())
    assert say(web, chat, "toilet runs").json()["scripted"] is False
    claude.fail = ConnectionError()
    assert say(web, chat, "book it").json()["scripted"] is True
    claude.fail = None
    assert say(same_visitor(web, demo()), chat, "toilet runs").json()["scripted"] is True


def test_the_cookie_is_never_stored_and_a_made_up_one_opens_nothing(postgres, clock):
    app = server(postgres, clock)
    web, chat = begin(app)
    with postgres.transaction() as tx:
        stored = tx.one("SELECT guest_hash FROM users WHERE role = 'homeowner'")["guest_hash"]
    assert stored != web.cookies["guest"]
    thief = TestClient(app)
    for cookie in (stored, "made-up"):
        thief.cookies.clear()
        thief.cookies.set("guest", cookie)
        assert say(thief, chat, "hello").status_code == 404


def test_servers_starting_together_set_the_database_up_once(postgres_url):
    with ThreadPoolExecutor(4) as pool:
        bases = list(pool.map(lambda _: Postgres(postgres_url), range(4)))
    assert rows(bases[0], "schema_migrations") == 1 and bases[0].migrate() == []
    for base in bases:
        base.close()


def test_a_bad_migration_leaves_nothing_behind(postgres, tmp_path):
    (tmp_path / "002_bad.sql").write_text("CREATE TABLE half_done (id INTEGER); SELECT * FROM no_such_table;")
    with pytest.raises(Exception, match="no_such_table"):
        postgres.migrate(tmp_path)
    assert rows(postgres, "schema_migrations") == 1
    with postgres.transaction() as tx:
        assert tx.one("SELECT to_regclass('half_done') AS t")["t"] is None


def test_the_setting_turns_it_on_and_the_page_is_told(postgres_url, monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("page")
    monkeypatch.setattr(api, "WEB", tmp_path)
    monkeypatch.setenv("PUBLIC_DEMO", "1")
    monkeypatch.setenv("DATABASE_URL", postgres_url)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with TestClient(api.from_env()) as web:
        assert web.get("/api/health").json() == {"ok": True, "practice": True, "demo": True, "saves_chats": True}


def test_a_database_that_is_down_gives_a_plain_answer(postgres_url, clock):
    base = Postgres(postgres_url)
    app = server(base, clock)
    web, chat = begin(app)
    base.pool.close()
    answer = say(web, chat, "hello")
    assert answer.status_code == 503 and answer.json()["detail"] == api.NO_ANSWER
    assert web.get("/api/health").status_code == 200
