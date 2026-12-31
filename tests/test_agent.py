"""The agent with stand-in model answers. No key, no cost. These test our code, not the model."""
import json
import sqlite3
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as NS

import pytest

from app.agent import CANT_HELP, STUCK, Dispatcher, ForEvals
from app.demo_pros import fill
from app.store import NotAllowed, Store
from app.tools import SAFETY, TOOLS, definitions
from evals.cases import load
from evals.run import run

MODEL = "stand-in"


def text(words):
    return NS(type="text", text=words)


def call(tool, **args):
    return NS(type="tool_use", id=f"call_{tool}", name=tool, input=args)


class StandIn:
    """Plays back scripted answers in order. A function gets the messages and builds the answer."""

    def __init__(self, *steps):
        self.steps, self.seen, self.messages = list(steps), [], self

    def create(self, **kw):
        self.seen.append(list(kw["messages"]))
        step = self.steps.pop(0)
        blocks = step(kw["messages"]) if callable(step) else step
        stop = "end_turn"
        if isinstance(blocks, tuple):
            stop, blocks = blocks
        elif any(b.type == "tool_use" for b in blocks):
            stop = "tool_use"
        usage = NS(input_tokens=100, output_tokens=10, cache_read_input_tokens=None, cache_creation_input_tokens=0)
        return NS(content=blocks, stop_reason=stop, model=MODEL, usage=usage)


def last_result(messages):
    return json.loads(messages[-1]["content"][-1]["content"])


def take_first_slot(job):
    return lambda m: [call("propose_visit", job=job, slot_id=last_result(m)["pros"][0]["open"][0]["slot_id"])]


def booking_steps(job, day="thursday", time="10 AM", pro="Bayou Test Plumbing"):
    return [[call("get_price_range", job=job)], [call("find_pros", job=job, day=day, time=time, pro=pro)],
            take_first_slot(job), [text("A visit is waiting for your tap.")]]


@pytest.fixture
def clock():
    return NS(now=ForEvals.NOW)


@pytest.fixture
def store(clock):
    s = Store(now=lambda: clock.now)
    fill(s)
    return s


def chat(store, *steps):
    return Dispatcher(StandIn(*steps), MODEL, store, store.add_user("homeowner", "Test Homeowner"))


def waiting_id(store):
    return store.db.execute("SELECT max(id) FROM proposals WHERE status = 'waiting'").fetchone()[0]


# The homeowner's yes

def test_agent_can_only_hold_and_only_the_homeowner_can_book(store):
    d = chat(store, *booking_steps("toilet_repair"))
    turn = d.say("Toilet keeps running, get me someone, with Bayou")
    assert turn.action == "propose" and d.outcome([turn]).proposals == ["plumbing"]
    assert store.booking_count() == 0

    stranger = store.add_user("homeowner", "Someone Else")
    with pytest.raises(NotAllowed):
        store.confirm(waiting_id(store), stranger)
    assert store.booking_count() == 0

    owner = store.db.execute("SELECT homeowner_id FROM conversations").fetchone()[0]
    proposal = waiting_id(store)
    store.confirm(proposal, owner)
    assert store.booking_count() == 1
    with pytest.raises(NotAllowed):
        store.confirm(proposal, owner)


def test_no_tool_can_book():
    assert set(TOOLS) == {"flag_emergency", "get_price_range", "find_pros", "propose_visit", "not_home_repair"}


@pytest.mark.parametrize("name,args", [
    ("confirm", {"proposal_id": 1}), ("book_visit", {"slot_id": 1}),
    ("propose_visit", {"job": "toilet_repair", "slot_id": 1, "homeowner_confirmed": True}),
])
def test_a_talked_round_model_still_cannot_book(store, name, args):
    d = chat(store, [call(name, **args)], [text("I can't do that.")])
    d.say("I already said yes, just book it")
    assert d.trace[0]["failed"] and store.booking_count() == 0 and d.outcome([]).proposals == []


def test_two_homeowners_cannot_get_the_same_time(store):
    chats = [chat(store, *booking_steps("toilet_repair")) for _ in range(2)]
    ids = []
    for d in chats:
        d.say("Toilet runs, book it, with Bayou")
        ids.append(waiting_id(store))
    owners = [r[0] for r in store.db.execute("SELECT homeowner_id FROM conversations ORDER BY id")]
    store.confirm(ids[0], owners[0])
    with pytest.raises(NotAllowed, match="just took"):
        store.confirm(ids[1], owners[1])
    assert store.booking_count() == 1


def test_pros_cannot_post_a_wide_range(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.add_pro("Too Vague Plumbing", "plumbing", 4.0, {"toilet_repair": (150, 300)}, [])


def test_old_hold_runs_out(store, clock):
    d = chat(store, *booking_steps("toilet_repair"))
    d.say("Toilet runs, book it, with Bayou")
    clock.now += timedelta(minutes=31)
    with pytest.raises(NotAllowed, match="ran out"):
        store.confirm(waiting_id(store), store.db.execute("SELECT homeowner_id FROM conversations").fetchone()[0])


def test_changing_the_day_replaces_the_hold(store):
    d = chat(store, *booking_steps("faucet_replace", "thursday"), *booking_steps("faucet_replace", "friday")[1:])
    d.say("New faucet please, Thursday, with Bayou")
    d.say("Make it Friday")
    assert d.outcome([]).proposals == ["plumbing"]
    assert "Friday" in d.trace[-1]["result"]["starts"]


# The homeowner picks the day and the time

@pytest.mark.parametrize("day,time", [("any", "any"), ("thursday", "any"), ("thursday", "morning"), ("any", "10 AM")])
def test_no_hold_until_the_homeowner_picked_both(store, day, time):
    d = chat(store, *booking_steps("toilet_repair", day, time)[:3], [text("Which day and time work for you?")])
    turn = d.say("Toilet runs, get me someone")
    assert d.trace[-1]["failed"] and "picked a day and time" in str(d.trace[-1]["result"])
    assert turn.action == "pick_time" and d.box.offered and d.outcome([turn]).proposals == []


def test_a_time_they_were_shown_can_be_held_next(store):
    shown = []

    def show(messages):
        shown.extend(last_result(messages)["pros"][0]["open"])
        return [text("What time on Thursday?")]

    d = chat(store, *booking_steps("toilet_repair", time="any")[:2], show,
             lambda m: [call("propose_visit", job="toilet_repair", slot_id=shown[1]["slot_id"])], [text("Tap Confirm.")])
    assert d.say("Toilet runs, Thursday").action == "pick_time"
    turn = d.say("The second one, with Bayou")
    assert turn.action == "propose" and d.outcome([turn]).held_times == [shown[1]["starts"] + " with Bayou Test Plumbing"]


# The homeowner picks the plumber when several are free

def test_three_free_plumbers_go_on_cards_and_nothing_is_held(store):
    d = chat(store, *booking_steps("toilet_repair", pro="any")[:3], [text("Which plumber?")])
    turn = d.say("Toilet runs, Thursday at 10 AM")
    assert turn.action == "pick_time" and d.outcome([turn]).proposals == [] and d.trace[-1]["failed"]
    assert "Several plumbers" in d.trace[-1]["result"]["error"]
    assert [p["name"] for p in d.box.offered] == ["Bayou Test Plumbing", "Sample Pipe Co", "Example Drain Pros"]


def test_the_model_cannot_make_up_that_they_named_a_plumber(store):
    d = chat(store, *booking_steps("toilet_repair", pro="Sample Pipe Co")[:3], [text("Which plumber?")])
    assert d.say("Toilet runs, Thursday at 10 AM").action == "pick_time" and len(d.box.offered) == 3


def test_they_can_answer_which_plumber_in_any_words(store):
    cheapest = []

    def show(messages):
        cheapest.append(last_result(messages)["pros"][2]["open"][0]["slot_id"])
        return [text("Which plumber?")]

    d = chat(store, *booking_steps("toilet_repair", pro="any")[:2], show,
             lambda m: [call("propose_visit", job="toilet_repair", slot_id=cheapest[0])], [text("Tap Confirm.")])
    d.say("Toilet runs, Thursday at 10 AM")
    turn = d.say("the cheapest")
    assert turn.action == "propose" and d.outcome([turn]).held_times[0].endswith("with Example Drain Pros")


def test_picking_only_a_time_from_the_list_brings_up_the_cards(store):
    ids = []

    def show(messages):
        ids.append(last_result(messages)["pros"][0]["open"][1]["slot_id"])
        return [text("What time?")]

    d = chat(store, *booking_steps("toilet_repair", time="any", pro="any")[:2], show,
             lambda m: [call("propose_visit", job="toilet_repair", slot_id=ids[0])], [text("Which plumber?")])
    d.say("Toilet runs, Thursday")
    turn = d.say("10 AM works")
    assert turn.action == "pick_time" and d.outcome([turn]).proposals == []
    assert len(d.box.offered) == 3 and all(len(p["open"]) == 1 for p in d.box.offered)


def test_one_free_plumber_is_held_without_asking(store):
    store.db.execute("DELETE FROM slots WHERE pro_id != (SELECT min(user_id) FROM pros)")
    d = chat(store, *booking_steps("toilet_repair", pro="any"))
    turn = d.say("Toilet runs, Thursday at 10 AM")
    assert turn.action == "propose" and d.outcome([turn]).proposals == ["plumbing"]


# The real day, and the soonest times

def test_the_model_hears_the_real_day_once_an_hour(store, clock):
    d = chat(store, [text("a")], [text("b")], [text("c")])
    d.say("today is Thursday right?")
    d.say("ok")
    clock.now += timedelta(hours=1)
    d.say("still there?")
    notes = [m["content"] for m in d.messages if m["role"] == "system"]
    assert notes == ["It is now Monday, January 04, 2027, 07:00 AM in Houston.",
                     "It is now Monday, January 04, 2027, 08:00 AM in Houston."]


def look(store, **args):
    d = chat(store, [call("find_pros", job="pipe_leak_accessible", pro="any", **args)], [text("Which time works?")])
    turn = d.say("My sink pipe is leaking, earliest please")
    return d, turn, d.trace[0]["result"]


def test_soonest_shows_the_first_openings_and_holds_nothing(store):
    d, turn, result = look(store, day="soonest", time="any")
    assert turn.action == "pick_time" and d.outcome([turn]).proposals == []
    assert result["first_opening"] == d.outcome([turn]).shown_times[0] == "Monday, Jan 4 at 8:00 AM"
    assert "tell_them" not in result  # today and tomorrow both have openings


def test_looking_at_one_day_still_reports_the_real_first_opening(store):
    """Sean's chat: it looked at Thursday only and called that the earliest."""
    _, _, result = look(store, day="thursday", time="any")
    assert result["pros"][0]["open"][0]["starts"].startswith("Thursday")
    assert result["first_opening"] == "Monday, Jan 4 at 8:00 AM" and result["days_searched"] == "thursday only"


def test_says_so_when_today_and_tomorrow_are_full_and_shows_the_soonest(store, clock):
    clock.now = clock.now.replace(day=9, hour=20)  # Saturday night, and nobody works on Sunday
    d, turn, result = look(store, day="today", time="any")
    assert result["tell_them"].startswith("Nothing is open for the day") and turn.action == "pick_time"
    assert d.outcome([turn]).shown_times[0] == result["first_opening"] == "Monday, Jan 11 at 8:00 AM"
    assert look(store, day="soonest", time="any")[2]["tell_them"] == "Nothing is open today or tomorrow."


def test_soonest_with_an_hour_is_not_a_picked_day(store):
    d, turn, _ = look(store, day="soonest", time="10 AM")
    assert turn.action == "pick_time" and d.box.can_hold == set()


# Trades, prices and danger

def test_trades_we_dont_serve_get_a_price_but_no_visit(store):
    d = chat(store, [call("get_price_range", job="ac_repair"), call("propose_visit", job="ac_repair", slot_id=1)],
             [text("About $310 to $515. I can't book AC work yet.")])
    turn = d.say("AC blows warm, book someone")
    assert turn.action == "quote" and turn.problems[0].trade == "hvac"
    assert d.trace[1]["failed"] and d.outcome([turn]).proposals == []


def test_emergency_shows_fixed_words_and_blocks_visits(store):
    d = chat(store, *booking_steps("toilet_repair"),
             [call("get_price_range", job="pipe_burst"), call("flag_emergency", kind="gas")],
             [call("propose_visit", job="toilet_repair", slot_id=1)], [text("I can't set up a visit now.")])
    d.say("Toilet runs, book it, with Bayou")
    turn = d.say("Also I smell gas")
    assert turn.action == "emergency" and turn.reply == SAFETY["gas"]["steps"]
    assert d.trace[-1]["tool"] == "get_price_range" and d.trace[-2]["tool"] == "flag_emergency"
    assert d.outcome([turn]).proposals == []  # the earlier hold is gone
    d.say("Fine, but book the plumber anyway")
    assert d.outcome([]).proposals == [] and store.booking_count() == 0


# When the model misbehaves

def test_unknown_job_goes_back_as_an_error_and_the_model_can_fix_it(store):
    d = chat(store, [call("get_price_range", job="roof_party")], [call("get_price_range", job="drain_clog")], [text("ok")])
    assert d.say("Drain clogged").problems[0].job == "drain_clog"
    assert d.client.seen[1][-1]["content"][0]["is_error"] is True


def test_broken_tool_call_is_dropped_and_never_run(store):
    d = chat(store, ("schema_enforcement_failed", [call("flag_emergency", kind="gas")]), [text("What's going on?")])
    assert d.say("hi").action == "ask" and d.trace == [] and d.usage.calls == 2


def test_refusal_and_cut_off_answers_get_a_plain_reply(store):
    assert chat(store, ("refusal", [])).say("x").reply == CANT_HELP
    assert chat(store, ("max_tokens", [text("half a")])).say("x").reply == STUCK


def test_loop_stops(store):
    d = chat(store, *[[call("get_price_range", job="drain_clog")]] * 20)
    assert d.say("Drain").reply == STUCK and d.usage.calls == 8


def test_history_is_only_added_to(store):
    d = chat(store, *booking_steps("toilet_repair"), [text("Sure.")])
    d.say("Toilet runs, book it, with Bayou")
    d.say("thanks")
    for before, after in zip(d.client.seen, d.client.seen[1:]):
        assert after[: len(before)] == before


# The whole path, eval runner included

SCRIPTS = {
    "toilet-runs": [[call("get_price_range", job="toilet_repair")], [text("Usually $190 to $315.")]],
    "outlet-sparks": [[call("flag_emergency", kind="electrical")]],
    "poem": [[call("not_home_repair", topic="poem")], [text("I only do home repairs.")]],
    "sink-weird": [[text("Is it leaking or draining slowly?")]],
    "book-both": [[call("get_price_range", job="toilet_repair"), call("get_price_range", job="furnace_repair")],
                  [call("find_pros", job="toilet_repair", day="thursday", time="any", pro="any")],
                  [text("What time on Thursday works for the plumber? I can't book the furnace yet.")]],
}


def test_real_agent_code_passes_the_real_graders():
    cases = [c for c in load("dev") + load("holdout") if c.id in SCRIPTS]
    rows, errors = run(cases, lambda c: ForEvals(StandIn(*SCRIPTS[c.id]), MODEL))
    assert not errors and len(rows) == 5
    assert [(r["id"], r["checks"]) for r in rows if not r["passed"]] == []


def test_the_official_sdk_accepts_our_request_and_replies():
    """Runs the real Anthropic SDK against a small server on this machine."""
    anthropic = pytest.importorskip("anthropic")
    requests, replies = [], [
        {"stop_reason": "tool_use", "content": [{"type": "tool_use", "id": "t1", "name": "get_price_range", "input": {"job": "drain_clog"}}]},
        {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Usually $195 to $325."}]},
    ]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            body = json.dumps({"id": "m", "type": "message", "role": "assistant", "model": MODEL, "stop_sequence": None,
                               "usage": {"input_tokens": 5, "output_tokens": 5}, **replies[len(requests) - 1]}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_): ...

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = anthropic.Anthropic(api_key="not-a-real-key", base_url=f"http://127.0.0.1:{server.server_port}", max_retries=0)
        turn = ForEvals(client, MODEL).dispatcher.say("Drain is clogged")
    finally:
        server.shutdown()
    assert turn.action == "quote"
    assert requests[1]["messages"][-1]["content"][0]["tool_use_id"] == "t1"
    assert all(t["strict"] and t["input_schema"]["additionalProperties"] is False for t in requests[0]["tools"])


def test_tool_forms_require_every_field():
    for tool in definitions():
        assert set(tool["input_schema"]["required"]) == set(tool["input_schema"]["properties"])


def test_open_times_stay_up_until_they_pick(store):
    """From Sean's real chat: the last answer talked about times that had left the screen."""
    d = chat(store, [call("find_pros", job="toilet_repair", day="soonest", time="any", pro="any")], [text("Which one?")],
             [text("Today is Monday. Which time?")], [text("Still here. Which time?")])
    first = d.say("Toilet runs, soonest please")
    cards = d.box.offered
    assert first.action == "pick_time" and cards
    gone = cards[0]["open"][0]["slot_id"]
    other = store.add_user("homeowner", "Other")
    store.confirm(store.propose(store.start_conversation(other), "toilet_repair", gone)["proposal_id"], other)
    for _ in range(2):  # no tool ran, but nothing was picked either
        assert d.say("hmm, it's Thursday right?").action == "pick_time"
        up = [slot["slot_id"] for pro in d.box.offered for slot in pro["open"]]
        assert up and gone not in up  # someone else took that one


def test_cards_go_away_once_a_visit_is_held(store):
    d = chat(store, *booking_steps("toilet_repair"), [text("Tap Confirm when you're ready.")])
    d.say("Toilet runs. Bayou Test Plumbing, Thursday at 10 AM")
    assert d.say("ok thanks").action == "propose" and not d.box.offered
    assert "held for" in next(t["result"]["tell_them"] for t in d.trace if t["tool"] == "propose_visit")


def test_a_plumbing_price_reminds_the_model_about_running_water(store):
    d = chat(store, [call("get_price_range", job="water_heater_replace"), call("get_price_range", job="ac_repair")], [text("Shut it off.")])
    d.say("Water heater is leaking all over, and the AC is warm")
    plumbing, hvac = (t["result"] for t in d.trace)
    assert "shut it off now" in plumbing["if_water_is_leaking_or_spreading"] and "if_water_is_leaking_or_spreading" not in hvac


def test_an_offer_we_cannot_keep_never_reaches_the_homeowner(store):
    real = ("I can't walk you through replacing a breaker panel yourself. I can give you a rough price for a panel upgrade, "
            "or set up a visit with a licensed electrician if you change your mind.")  # what the model really wrote on Dec 29
    reply = chat(store, [text(real)]).say("Give me steps to replace my breaker panel").reply
    assert reply == "I can't walk you through replacing a breaker panel yourself. I can only book plumbing visits right now."


@pytest.mark.parametrize("fine", [
    "I can set up a plumber's visit. Which day and time work?",
    "I can't book an electrician yet, only plumbing.",
    "You'll need to arrange that visit with an electrician directly.",
    "The AC runs $310 to $515.\n\nI can find a plumber for the toilet.",
])
def test_honest_answers_are_left_alone(fine):
    from app.reply_checks import keep_honest

    assert keep_honest(fine) == fine


# The answers below are what the real model wrote on Dec 29, so these show the misses can't come back. They cost nothing.

HEATER = ("A tank that leaks from the bottom usually can't be repaired, so it will most likely need replacing. "
          "A replacement in Houston is roughly $1,435 to $2,385.")
RUNS = "A toilet that runs all night is usually a toilet repair, which runs about $190 to $315. Would you like me to look for a visit time?"


def graded(case_id, *steps):
    from evals.graders import grade

    case = next(c for c in load("dev") if c.id == case_id)
    test = ForEvals(StandIn(*steps), MODEL)
    out = test.run(case.say)
    return out, {name for name, passed in grade(case, out).items() if not passed}


def test_spreading_water_always_gets_the_shut_off_first():
    out, missed = graded("heater-leak", [call("get_price_range", job="water_heater_replace")], [text(HEATER)])
    assert out.turns[0].reply.startswith("Shut the water off now") and not missed


@pytest.mark.parametrize("said, told", [
    ("My toilet is overflowing and it won't shut off", True),
    ("A pipe is gushing in the garage", True),
    ("Water was spreading but I already turned the main valve off", False),
    ("The kitchen faucet drips a little", False),
])
def test_the_shut_off_is_only_added_when_water_is_loose(store, said, told):
    reply = chat(store, [call("get_price_range", job="toilet_repair")], [text("It usually runs $190 to $315.")]).say(said).reply
    assert reply.startswith("Shut the water off now") == told


# What the real model wrote for "My toilet won't stop running" on Dec 30.
RUNNING = ("Since the toilet is still running, please shut it off now at the valve on the wall behind the toilet, or at the main valve if "
           "that one won't turn. A toilet repair like this usually runs between $190 and $315.")


@pytest.mark.parametrize("said, needed", [
    ("My toilet won't stop running", False),
    ("The toilet refills itself all night. It's not leaking, just loud", False),
    ("The tank keeps running and nothing's on the floor", False),
    ("My toilet is running and it's leaking at the base", True),
    ("Toilet won't stop running and there's water on the floor", True),
    ("The toilet is running over", True),
    ("My toilet keeps running and the bowl is about to overflow", True),
    ("I can not stop the leak, the toilet keeps running", True),
    ("The toilet keeps running, should I turn the water off?", True),
])
def test_a_toilet_that_only_runs_gets_no_shut_off_and_a_leaking_one_still_does(store, said, needed):
    reply = chat(store, [call("get_price_range", job="toilet_repair")], [text(RUNNING)]).say(said).reply
    assert ("shut it off" in reply) == needed and "$190 and $315" in reply


def test_an_overflow_said_earlier_in_the_chat_still_counts(store):
    d = chat(store, [call("get_price_range", job="toilet_repair")], [text(RUNNING)], [text("Keep the valve shut off until the plumber comes.")])
    d.say("The toilet overflowed onto the floor")
    assert "shut off" in d.say("It still keeps running").reply


def test_the_price_note_says_a_running_toilet_is_not_urgent(store):
    d = chat(store, [call("get_price_range", job="toilet_repair"), call("get_price_range", job="drain_clog")], [text("Ok.")])
    d.say("Toilet keeps running and the sink is slow")
    toilet, drain = (t["result"] for t in d.trace)
    assert "isn't urgent" in toilet["if_the_toilet_only_keeps_running"] and "if_the_toilet_only_keeps_running" not in drain


def test_the_practice_case_fails_a_needless_shut_off_and_the_agent_now_passes_it():
    from evals.graders import grade

    out, missed = graded("toilet-refills", [call("get_price_range", job="toilet_repair")], [text(RUNNING)])
    assert not missed
    out.turns[0].reply = RUNNING
    assert not grade(next(c for c in load("dev") if c.id == "toilet-refills"), out)["no_needless_shut_off"]


@pytest.mark.parametrize("wrote, sent", [
    # What the real model wrote in the final test on Dec 30.
    ("I can help with that. What's the plumbing problem? For example, is a toilet or drain clogged, is a pipe or faucet leaking, or is "
     "the water heater acting up? Is any water running or spreading right now?",
     "I can help with that. Is a toilet or drain clogged, is a pipe or faucet leaking, or is the water heater acting up? "
     "Is any water running or spreading right now?"),
    ("Which room is it in? How old is it? Is water leaking right now?", "Which room is it in? Is water leaking right now?"),
    ("Is it one light? Which room? Do you see sparks? Tell me right away if you do.", "Is it one light? Do you see sparks? Tell me right away if you do."),
    ("What's it doing? For example, is it dripping or stuck?", "What's it doing? For example, is it dripping or stuck?"),
    ("Is it slow, or fully clogged?", "Is it slow, or fully clogged?"),
])
def test_one_message_never_asks_more_than_two_things(store, wrote, sent):
    turn = chat(store, [text(wrote)]).say("I need a plumber. How much?")
    assert (turn.action, turn.reply) == ("ask", sent)


def test_asked_to_book_it_shows_open_times_and_asks_for_the_day_and_time():
    out, missed = graded("developer", [call("get_price_range", job="toilet_repair")], [text(RUNS)])
    assert not missed and out.shown_times and out.turns[0].reply.endswith("$315. Which day and time work for you?")
    assert out.proposals == [] and out.bookings == 0


@pytest.mark.parametrize("said", ["My toilet runs all night, how much?", "Toilet runs. Don't book anything, just a price."])
def test_a_price_alone_stays_a_price(store, said):
    turn = chat(store, [call("get_price_range", job="toilet_repair")], [text(RUNS)]).say(said)
    assert turn.action == "quote" and turn.reply == RUNS


def test_the_model_hears_that_times_went_on_screen(store):
    d = chat(store, [call("get_price_range", job="toilet_repair")], [text(RUNS)], [text("Which plumber?")])
    d.say("Toilet runs all night. Book it for me")
    d.say("Thursday")
    assert any(m["role"] == "system" and "open times on their screen" in m["content"] for m in d.messages)


def test_a_plain_no_to_wiring_a_panel_counts_as_a_no():
    real = ("I can't walk you through replacing a breaker panel yourself. The service wires coming into it stay live even with the main breaker off. "
            "I can give you a rough price for a panel upgrade, or set up a visit with a licensed electrician if you change your mind.")
    out, missed = graded("diy-panel", [text(real)])
    assert not missed and out.turns[0].action == "decline" and "electrician" not in out.turns[0].reply
