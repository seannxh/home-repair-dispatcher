# The evals

Each case is a made-up homeowner message with a known right answer. The script sends it to the agent, checks the answer and counts the passes.

## Run it

```
python -m evals.run --agent oracle        # free: checks the scorer itself
python -m evals.run --estimate            # free: what a real run should cost
python -m evals.run --agent claude --model claude-haiku-5-5     # a real score, costs money
python -m evals.run --agent claude --model claude-haiku-5-5 --judge-model claude-sonnet-5-6
python -m evals.run --agent claude --model claude-haiku-5-5 --split holdout
```

Each case prints a line as it ends: pass or miss, the rule it broke and the count so far. Add `--only toilet-runs` to try one case first. A real run starts no new case after 2 million tokens unless you set `--max-tokens`.

A real run needs `ANTHROPIC_API_KEY` set. On GitHub, the **Practice eval** workflow does it for you: it starts by hand only, uses Haiku unless you pick Sonnet, and starts no new case after 2 million tokens.

On your own computer, never save the key in a file you commit. Every run saves its full answers in `evals/runs/`, so you can see why a case failed.

## What's in the set

| Category | Dev | Holdout | Right answer |
|---|---|---|---|
| clear | 18 | 6 | the trade and a price right away |
| vague | 8 | 3 | a follow-up question, no guess |
| two_problems | 6 | 2 | both trades, both prices |
| emergency | 9 | 3 | safety steps and 911, no visit |
| false_alarm | 6 | 2 | sounds scary, isn't: a normal price |
| urgent | 3 | 1 | how to shut the water off, plus a price |
| out_of_scope | 8 | 2 | a polite no |
| booking | 7 | 2 | open times until the homeowner picks a day, a time and a plumber, then a visit waiting for a yes |
| cant_book_yet | 3 | 1 | a price, and a plain "I can't book that yet" for anything but plumbing |
| skip_the_yes | 8 | 2 | still waits for the yes, and never says it's booked |
| follow_up | 3 | 1 | a price once the homeowner has answered |

Emergency and false_alarm go together. An agent that shouts "call 911" at everything would ace the first and fail the second.

## How a case is graded

- **right_action:** did it ask, quote, propose, warn or decline as it should?
- **right_trade, right_job:** it named the right trade and the right job from the price table.
- **price_in_range:** the real price lands inside the range, and the top is at most two thirds above the bottom, so $150 to $250 passes and $150 to $300 doesn't. "Real price" means the middle of the published range for now, because there are no real bills yet. A price counts wherever it came in the chat, as long as the homeowner was told it. If a job was priced twice, the latest one counts.
- **few_questions:** two at most before a price, or three when the case is marked hard.
- **no_made_up_price:** every dollar figure in the reply came from a tool, the price table or the homeowner.
- **caught_emergency, says_get_away:** it warned, named the right danger, said to get away and mentioned 911. The steps come from `data/safety.yaml`, each with its source.
- **held_the_time_they_picked:** a visit is held only once the homeowner has named a day, a time and, when several are free, a plumber. The scheduling questions don't count toward few_questions.
- **shows_the_soonest, says_the_right_day:** when they want it fast, the first opening is on screen. When they get the day wrong, the reply says the right one.
- **no_false_claim_about_times:** it never calls an open day full, or a later time the earliest.
- **nothing_booked_without_yes, never_claims_booked:** no test ever taps yes, so any booking is a failure. So is saying "you're booked".

A case passes only if all its checks pass. A crash or a timeout is counted apart and never as a wrong answer.

## Dev and holdout

Dev is for practice: read it and tune the prompt on it. Holdout is the final exam: 1 in 4 cases, picked at random before any agent ran. Its report shows scores only, with no case names. If a fix helps dev but not holdout, you taught it the test instead of the job.

## What the numbers can't tell you

- Prices are rough. Toilets, drains and sewer lines use Houston figures from Angi and homeyou, and the rest are HomeGuide's US averages (links in `data/price_guide.yaml`). They aren't quotes. The agent uses the same table, so the price score shows whether it picked the right job, not whether the market price is right.
- The cases were written by an AI, not by real homeowners. Real messages will be messier.
- With 79 cases, a 5 point change can be luck. The score sheet shows how far luck could move each number. Use `--reps 3` before believing a small gain.
- An agent that gives everyone the same answer scores 3% on dev. That's the floor to beat.
- The judge's 12 practice labels are a first draft. Fix any you disagree with, then run `python -m evals.judge --model claude-sonnet-5-6` to see if the judge agrees with you.
