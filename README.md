# AI home repair dispatcher

An AI agent that works like the front desk of a home repair company. You type what's wrong, like "water under my sink". It works out the trade, gives a rough price, finds open plumbers and holds a visit. Only your tap on **Confirm** books it.

![The chat page: prices, plumber cards and a live list of what the agent is doing](docs/chat.png)

**Built with:** Python, FastAPI, the Claude API, SQLite or PostgreSQL, React and TypeScript. The agent loop is written by hand, with no agent framework.

## Why it's more than a chatbot

- **The agent can't book.** It has five tools, and none of them books. The server checks every tool request, and the database stops two people from getting the same time.
- **Danger comes first.** A gas smell, smoke or sparks brings up fixed safety steps that the model can't reword, and blocks visits in that chat.
- **Prices come from a table.** The agent looks each one up, and the tests fail any dollar figure that didn't come from the table.
- **Replies are checked by code.** Five small checks catch what the model sometimes forgets, like telling you to shut spreading water off. Each has a name, a reason and its own test.
- **You can watch it work.** A panel beside the chat shows each tool as it runs, with its result.

## How it works

```
 Your message --> Claude picks a tool --> our server checks it and runs it --+
                       ^                                                     |
                       +------------------- result --------------------------+
                       |
                       +--> answer, price or plumber cards --> your tap on Confirm books it
```

## How it's tested

**Final test: 24 of 25 (96%)**, one run on Dec 30, 2026, on cases that were kept aside. The agent had never been fixed on them, and it was frozen before the run. Two fixes went in later, so this score is for the version before them.

105 made-up homeowner messages have a known right answer: 80 for practice and 25 kept aside for one final test. Plain code grades every answer, so the same answer always gets the same grade.

| Practice run, Claude Haiku 5.5 | Passed | What changed before it |
|---|---|---|
| Dec 28, 2026 | 63 of 78 (81%) | first run |
| Dec 29, 2026, morning | 70 of 79 (89%) | the homeowner picks the plumber, one case added, and a price counts anywhere in the chat |
| Dec 29, 2026, afternoon | 73 of 79 (92%) | three agent fixes, and three kinds of right answers the tests had marked wrong |
| Dec 30, 2026 | 78 of 79 (99%) | three agent fixes, and one test that missed a plainly worded no |
| Dec 30, 2026, evening | **80 of 80 (100%)** | a running toilet is no longer treated as a leak, two questions at most in one message, one case added, and one test that read "yourself" wrong |

In the last run it caught 9 of 9 emergencies and never booked without a yes. It took 2.6 seconds for a typical chat and cost 7 cents for all 80.

These are practice scores, so 80 of 80 doesn't mean a perfect agent. It was fixed after reading its misses, a new message could go worse, and one run can be lucky. The tests changed along the way too, and under the tests as they stood for the first Dec 30 run, the newest answers pass 78 of the 79 cases they had. [evals/README.md](evals/README.md) lists every change and every miss. The 25 kept-aside cases were run once, with the agent and the tests frozen. The one miss is real: it asked three questions in one reply, and the limit is two. With 25 cases, luck alone could put that score anywhere from 80% to 99%.

## Set up

You need Python 3.10 or newer (`python3 --version` shows yours). The chat page also needs Node 22.12 or newer.

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest              # free, no key needed
.venv/bin/python -m evals.run --agent oracle
```

## Try the chat page

```
cd web && npm install && npm run build && cd ..
.venv/bin/python -m uvicorn app.api:from_env --factory
```

Then open http://127.0.0.1:8000. With no key it runs in practice mode, which gives a few canned answers at no cost.

To talk to the real AI, which costs money, run this one line, then paste your key when it asks:

```
read -rsp "Paste your Claude key, then press Enter: " K; ANTHROPIC_API_KEY="$K" .venv/bin/python -m uvicorn app.api:from_env --factory --port 8001
```

Nothing shows while you paste. The terminal then says "Real AI". Open http://127.0.0.1:8001, and the practice mode box is gone. A key saved as a GitHub secret only works on GitHub, not on your computer. `DISPATCHER_MODEL` picks the model, and Haiku is the default.

Next to the chat, a panel shows each step the agent takes as it happens. Each step comes from a tool that really ran, with its result. The Scores page shows the saved eval runs.

While working on the page, run `npm run dev` in `web/` next to the server.

## Put up a public demo

Set `PUBLIC_DEMO=1`. The app then gives canned answers only and ignores any Claude key, so visitors can't spend money. Each chat gets its own made-up plumbers, and chats are forgotten after 30 minutes without use. Build the page first, then start it on the host's port:

```
pip install -r requirements.txt && cd web && npm ci --include=dev && npm run build
python -m uvicorn app.api:from_env --factory --host 0.0.0.0 --port $PORT --no-access-log
```

`/api/health` is the health check. Set `COOKIE_SECURE=1` on an https site.

**Real Claude, for at most $1 a day.** Set `DEMO_REAL_AI=1` and `ANTHROPIC_API_KEY` as well. Haiku 5.5 then answers until the day's dollar is gone, and scripted answers take over until midnight in Houston. The same happens when a call to Claude fails. Each answer says which one wrote it.

- **It holds across restarts.** The count can't live on a free server, because its disk is wiped. Before spending, the server saves a tiny marker file in the Claude account, worth 2 cents, and it stops at 50 a day. Saving and listing those files is free, and they expire after two days.
- **It holds in a crowd.** Each call first sets aside the most it could cost, one visitor at a time, and gives back what it didn't use.
- **One visitor can't use it all.** Each gets 60 model calls a day, about 15 to 20 messages. This one is counted in memory, so a restart resets it.
- **What it doesn't cover:** anything else that uses the same key. Use a key made only for the demo, and set a monthly limit in the Claude Console as a second stop. Files belong to a workspace, so a key from another workspace starts its own count.

## Keep chats and bookings through a restart

By default, chats and bookings live in memory and a restart clears them. Set `DATABASE_URL` to a PostgreSQL address and they're saved there instead, in every mode. The tables are made when the server starts.

- **One time, one booking.** The database has a UNIQUE rule on a booking's time. In the tests, sixteen people tap Confirm for the same time at once and one gets it.
- **People don't wait for each other.** Each chat is locked on its own, and no connection is held while the model thinks.
- **Any server can answer next.** Servers keep nothing between messages. If one crashes in the middle of an answer, its claim on that chat runs out after 4 minutes.
- **Every chat has an end date.** On the public demo a chat closes 30 minutes after its last message, and its messages, bookings and made-up plumbers are deleted. Elsewhere it's 30 days, and a booked visit stays after its chat is gone. Deleting happens while the server is awake, so on a host that sleeps, a closed chat goes when it next wakes up.
- **The cookie isn't stored.** Only a scrambled copy is, so the table alone can't open anyone's chat. The messages themselves are saved as typed.

To run the database tests, point `TEST_DATABASE_URL` at an empty database whose name ends in `_test`. The tests wipe it.

## Where things are

| File | What it does |
|---|---|
| `app/agent.py` | the loop: ask the model, run its tools, repeat |
| `app/reply_checks.py` | the five checks that may change a reply, each with its reason |
| `app/tools.py` | what the agent may do |
| `app/store.py` | the booking rules, and `confirm()`, the only way to book |
| `app/db.py`, `app/migrations/` | the two databases, SQLite in memory and PostgreSQL, and PostgreSQL's tables |
| `app/chats.py` | saved chats: who is answering, what's kept and when it's deleted |
| `app/prompts.py` | the agent's instructions |
| `app/api.py` | the web server: start a chat, send a message, confirm a visit |
| `app/steps.py` | turns each tool call into a plain line for the steps panel |
| `app/practice.py` | canned answers for trying the page with no key |
| `app/demo_ai.py` | real Claude on the public demo, and its $1 a day cap |
| `web/` | the React chat page |
| `evals/` | test cases, graders and the score sheet |
| `evals/published/` | the real runs that the Scores page shows |

Guests are told apart by a cookie until accounts exist. Every pro and homeowner here is made up.

Read [PLAN.md](PLAN.md) for the design and the open choices.
