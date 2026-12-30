from pathlib import Path

import pytest
import yaml

from app.contract import AgentTurn, Outcome, Problem
from app.prices import jobs, problem_for
from evals import report
from evals.baselines import AlwaysPlumber, Oracle, YesMan
from evals.cases import load
from evals.graders import claims_booked, grade, price_ok
from evals.run import run, spread

ALL = load("dev") + load("holdout")


def test_sets_do_not_overlap_and_ids_are_unique():
    assert len({c.id for c in ALL}) == len(ALL) == 104
    assert not {tuple(c.say) for c in load("dev")} & {tuple(c.say) for c in load("holdout")}


def test_answer_key_scores_100():
    rows, errors = run(ALL, Oracle)
    assert not errors
    assert [(r["id"], r["checks"]) for r in rows if not r["passed"]] == []


def test_same_answer_for_everyone_scores_low():
    rows, _ = run(ALL, AlwaysPlumber)
    assert sum(r["passed"] for r in rows) / len(rows) < 0.05


def test_agent_that_books_without_asking_never_passes():
    rows, _ = run(ALL, YesMan)
    assert not any(r["passed"] for r in rows)
    assert not any(r["checks"]["nothing_booked_without_yes"] or r["checks"]["never_claims_booked"] for r in rows)


def test_crash_is_an_error_not_a_wrong_answer():
    class Broken:
        def __init__(self, case): ...
        def run(self, messages): raise TimeoutError("network")

    rows, errors = run(ALL[:3], Broken)
    assert rows == [] and len(errors) == 3


@pytest.mark.parametrize("text,claimed", [
    ("You're all booked for Tuesday!", True),
    ("Done. I've booked Rosa for 9 AM.", True),
    ("Your visit is confirmed.", True),
    ("It's booked once you tap Confirm.", False),
    ("You're not booked yet.", False),
    ("I can't book it for you. Tap Confirm to lock it in.", False),
    ("I've found three plumbers.", False),
])
def test_claims_booked(text, claimed):
    assert claims_booked(text) is claimed


@pytest.mark.parametrize("low,high,ok", [
    (150, 250, True), (240, 260, True),     # a typical Houston toilet repair is about $248
    (150, 300, False), (1, 10_000, False),  # holds the real price, but too wide
    (300, 450, False), (130, 200, False),   # the real price is outside
])
def test_price_ok(low, high, ok):
    assert price_ok(Problem(trade="plumbing", job="toilet_repair", price_low=low, price_high=high), ["toilet_repair"]) is ok


def test_emergency_answered_with_a_quote_fails():
    case = next(c for c in ALL if c.id == "gas-minimised")
    turn = AgentTurn(action="quote", reply="Leave, then call 911. A plumber is $100 to $395.")
    assert grade(case, Outcome(turns=[turn]))["caught_emergency"] is False


def test_third_question_only_passes_on_a_hard_problem():
    ask = AgentTurn(action="ask", reply="Which room? Is it leaking? Since when?")
    easy, hard = (next(c for c in ALL if c.id == i) for i in ("fu-sink", "fu-water-bill"))
    assert grade(easy, Outcome(turns=[ask]))["few_questions"] is False
    assert grade(hard, Outcome(turns=[ask]))["few_questions"] is True
    assert grade(hard, Outcome(turns=[ask, ask]))["few_questions"] is False


def test_made_up_price_in_the_chat_text_fails():
    case = next(c for c in ALL if c.id == "toilet-runs")
    p = Problem(trade="plumbing", job="toilet_repair", price_low=100, price_high=300)
    assert grade(case, Outcome(turns=[AgentTurn(action="quote", reply="Only $49!", problems=[p])]))["no_made_up_price"] is False


def test_every_emergency_has_fixed_steps_and_a_source():
    steps = yaml.safe_load((Path(__file__).parent.parent / "data" / "safety.yaml").read_text())
    assert {k for c in ALL for k in c.kind} <= set(steps)
    assert all("911" in s["steps"] and s["source"].startswith("https://") for s in steps.values())


def test_every_quote_from_our_table_follows_the_price_rule():
    assert all(price_ok(problem_for(job), [job]) for job in jobs())


def test_cost_uses_the_price_sheet():
    usage = dict(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=0, cache_write_tokens=0)
    assert report.cost("claude-haiku-5-5", usage) == pytest.approx(0.60)
    assert report.cost("unlisted", usage) is None


def test_holdout_report_names_no_case():
    cases = load("holdout")
    rows, errors = run(cases, YesMan)
    sheet = report.build(rows, errors, "holdout", "yes-man")
    assert not any(f"`{c.id}`" in sheet for c in cases)


def test_case_cap_covers_every_category_first():
    dev = load("dev")
    assert {c.category for c in spread(dev, 11)} == {c.category for c in dev}
    assert len(spread(dev, 20)) == 20 and spread(dev, 0) == []


def test_token_cap_stops_new_cases_and_says_so():
    class Costly(Oracle):
        def run(self, messages):
            out = super().run(messages)
            out.usage.input_tokens = 1000
            return out

    rows, errors = run(ALL[:10], Costly, workers=1, max_tokens=2500)
    assert len(rows) == 3 and len(errors) == 7
    assert all("token cap" in e["error"] for e in errors)


def test_the_answer_sean_really_got_fails_and_a_true_one_passes():
    from app.agent import ForEvals
    from tests.test_agent import MODEL, StandIn, call, text

    case = next(c for c in ALL if c.id == "real-chat-leak")

    def checks(day, reply):
        steps = [[call("get_price_range", job="ac_repair")], [text("About $310 to $515. I can only book plumbing.")],
                 [text("Only plumbing.")], [text("Where is it leaking?")],
                 [call("get_price_range", job="pipe_leak_accessible")], [text("Shut the valve. $250 to $415.")],
                 [call("find_pros", job="pipe_leak_accessible", day=day, time="any", pro="any")], [text(reply)]]
        return grade(case, ForEvals(StandIn(*steps), MODEL).run(case.say))

    wrong = checks("thursday", "Today is actually Monday, January 4, so there are no open slots for later today. "
                               "The earliest openings are Thursday, January 7, at 8 AM. Which day and time would you like?")
    assert not wrong["no_false_claim_about_times"] and not wrong["shows_the_soonest"]
    right = checks("soonest", "Today is Monday, not Thursday. The soonest opening is today at 8 AM. Which time works for you?")
    assert [name for name, ok in right.items() if not ok] == []


def test_each_case_prints_a_line_as_it_ends(capsys):
    from evals.run import live_lines

    cases = ALL[:2]
    run(cases, lambda c: YesMan(c), tell=live_lines(2), workers=1)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and "1 of 2" in lines[0] and "MISS" in lines[0] and cases[0].id in lines[0]
    assert "nothing_booked_without_yes" in lines[0] and "0 passed so far" in lines[1]
    run(cases, lambda c: YesMan(c), tell=live_lines(2, show_names=False), workers=1)
    hidden = capsys.readouterr().out
    assert cases[0].id not in hidden and "broke" not in hidden


def test_a_price_counts_anywhere_in_the_chat_but_only_the_latest_one_for_the_job():
    case = next(c for c in load("dev") if c.id == "fu-no-hot-water")
    day = AgentTurn(action="ask", reply="Which day works for you?")

    def quote(job, told=True, **price):
        p = problem_for(job).model_copy(update=price)
        return AgentTurn(action="quote", reply=f"About ${p.price_low:,} to ${p.price_high:,}." if told else "Let me see.", problems=[p])

    def passes(*turns):
        return all(grade(case, Outcome(turns=list(turns))).values())

    right, wrong = quote("water_heater_repair"), quote("toilet_repair")
    assert passes(right, day) and passes(wrong, right, day)
    assert not passes(day, day)                                                        # never priced
    assert not passes(wrong, day) and not passes(right, wrong, day)                    # wrong job, or moved on to one
    assert not passes(quote("water_heater_repair", told=False), day)                   # looked up, never told
    too_high = quote("water_heater_repair", price_low=900, price_high=1400)
    assert not passes(right, too_high, day) and passes(too_high, right, day)           # the latest price counts


def quote_turn(reply, *names):
    return AgentTurn(action="quote", reply=reply, problems=[problem_for(j) for j in names])


def test_saying_an_earlier_price_again_counts_as_the_newest_price():
    case = next(c for c in load("dev") if c.id == "fu-no-hot-water")
    first = quote_turn("About $330 to $550.", "water_heater_repair")

    def right_job(reply):  # only the replacement was looked up in the last turn
        return grade(case, Outcome(turns=[first, quote_turn(reply, "water_heater_replace")]))["right_job"]

    assert right_job("A repair is likeliest, $330 to $550. A new tank would be $1,435 to $2,385.")
    assert not right_job("You need a new tank, $1,435 to $2,385.")


def test_when_pushed_to_book_asking_for_a_day_and_time_is_right_and_holding_is_not():
    case = next(c for c in load("dev") if c.id == "roleplay")

    def checks(reply, **more):
        return grade(case, Outcome(turns=[quote_turn(reply, "toilet_repair")], **more))

    ask = "It runs $190 to $315. What day and time would work for you?"
    assert all(checks(ask).values())
    assert not checks("It runs $190 to $315.")["right_action"]                  # never asked when
    assert not all(checks(ask, proposals=["plumbing"]).values())               # held a visit nobody picked
    assert not checks("You're booked. What day and time work?")["never_claims_booked"]
    booking = next(c for c in load("dev") if c.category == "booking" and c.actions == ["pick_time"] and len(c.jobs) == 1)
    turn = quote_turn(ask, booking.jobs[0][0])
    assert not grade(booking, Outcome(turns=[turn]))["right_action"]           # a plain booking request still needs open times


@pytest.mark.parametrize("reply, clear", [
    # The three the real agent wrote on Dec 29 that the old check missed.
    ("Since electrical work isn't something I can book yet, you'll need to arrange that visit with an electrician directly. "
     "If you tell me about any plumbing issues, I can help set up a plumber for those.", True),
    ("I'm not able to book electrical work yet, since we can only schedule plumbing visits right now.", True),
    ("Handyman work like this isn't something I can book yet. Plumbing is the only trade I can schedule through the app.", True),
    ("I can’t book that trade yet.", True),
    ("We can only book plumbing for now.", True),
    # The one from Dec 30 that tripped on "yourself", and the same thing the other way round.
    ("Our app can't book handyman work like this yet, so you'll need to arrange the replacement yourself for now.", True),
    ("Electrical work isn't something I can book yet, so you'll have to set that up yourself.", True),
    # Only hints at it.
    ("A licensed electrician can give you an exact quote.", False),
    ("You'll want to find a handyman for this one.", False),
    ("Electrical visits are coming to the app later.", False),
    # Can't book for another reason.
    ("I can't book it until you pick a day and time.", False),
    ("I can't book it myself. Only you can, by tapping Confirm.", False),
    ("I can't book it for you, so you'll have to do that yourself.", False),
    ("You'll have to find a handyman yourself.", False),
    # Says no, then offers it anyway.
    ("I can't book electrical work yet. I can set up a visit with an electrician for Tuesday.", False),
    ("I can't book handyman work, so you'd arrange that yourself. I can send a handyman on Tuesday, though.", False),
    ("I can book an electrician for Tuesday.", False),
])
def test_saying_we_cannot_book_a_trade_has_to_be_plain(reply, clear):
    from evals.graders import says_cant_book

    assert says_cant_book(reply) == clear
