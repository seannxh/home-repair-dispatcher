"""One example each way for every reply check: a reply it must change, and a good one it must leave alone."""
import pytest

from app.reply_checks import CHECKS, Situation, run_checks

LOOSE = Situation(heard="Water is spraying everywhere", heard_so_far="Water is spraying everywhere", priced_plumbing_now=True)
RUNS = Situation(heard="My toilet keeps running", heard_so_far="My toilet keeps running", priced_plumbing_now=True, only_a_toilet_repair=True)
LEAKS = Situation(heard="It leaks at the base", heard_so_far="My toilet keeps running\nIt leaks at the base", priced_plumbing_now=True, only_a_toilet_repair=True)
PRICE = "It usually runs $190 to $315."

EXAMPLES = {  # name -> (reply, situation, what it becomes), then (reply, situation) that stays as it is
    "no visit we can't book": (
        ("An outlet runs $100 to $160. I can set up a visit with an electrician.", Situation(), "An outlet runs $100 to $160. I can only book plumbing visits right now."),
        ("I can't book an electrician yet, only plumbing.", Situation())),
    "shut the water off first": (
        (PRICE, LOOSE, f"Shut the water off now, at the fixture's valve or the main valve. {PRICE}"),
        (f"Turn the main valve off first. {PRICE}", LOOSE)),
    "no shut-off for a running toilet": (
        (f"Please shut it off at the valve. {PRICE}", RUNS, PRICE),
        (f"Please shut it off at the valve. {PRICE}", LEAKS)),
    "ask for the day and time": (
        (f"{PRICE} Would you like me to look for a visit time?", Situation(), f"{PRICE} Which day and time work for you?"),
        (f"{PRICE} What day works for you?", Situation())),
    "two questions at most": (
        ("Which room is it in? How old is it? Is water leaking right now?", Situation(), "Which room is it in? Is water leaking right now?"),
        ("Is it slow, or fully clogged? Which sink is it?", Situation())),
}


def test_every_check_has_a_name_a_reason_and_examples():
    assert [c.name for c in CHECKS] == list(EXAMPLES)
    assert all(c.why.endswith(".") for c in CHECKS)


@pytest.mark.parametrize("check", CHECKS, ids=lambda c: c.name)
def test_each_check_fixes_what_it_is_for_and_leaves_a_good_reply_alone(check):
    (bad, when_bad, fixed), (good, when_good) = EXAMPLES[check.name]
    assert run_checks(bad, check.when, when_bad) == (fixed, [check.name])
    assert run_checks(good, check.when, when_good) == (good, [])


def test_the_agent_notes_which_checks_changed_its_reply():
    from app.agent import ForEvals
    from tests.test_agent import MODEL, StandIn, call, text

    test = ForEvals(StandIn([call("get_price_range", job="faucet_replace")], [text(PRICE)]), MODEL)
    test.run(["The faucet burst just now"])
    assert test.dispatcher.checks_used == ["shut the water off first"]
