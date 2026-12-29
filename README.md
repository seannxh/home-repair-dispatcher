# AI home repair dispatcher

A homeowner describes a problem. One agent works out the trade, asks a question or two, gives a rough price and shows open times. Once the homeowner picks a day and time, it holds that visit with a plumber. The homeowner's tap is what books it.

Read [PLAN.md](PLAN.md) for the design and open choices, and [evals/README.md](evals/README.md) for the tests.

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

## Where things are

| File | What it does |
|---|---|
| `app/agent.py` | the loop: ask the model, run its tools, repeat |
| `app/tools.py` | what the agent may do |
| `app/store.py` | the database, and `confirm()`, the only way to book |
| `app/prompts.py` | the agent's instructions |
| `app/api.py` | the web server: start a chat, send a message, confirm a visit |
| `app/steps.py` | turns each tool call into a plain line for the steps panel |
| `app/practice.py` | canned answers for trying the page with no key |
| `web/` | the React chat page |
| `evals/` | test cases, graders and the score sheet |
| `evals/published/` | the real runs that the Scores page shows |

The first real run, on December 28, 2026, passed 63 of 78 practice cases on Haiku. That was under an older rule, before the homeowner picked the plumber, so the next score won't compare exactly. Chats and bookings live in memory, so a restart clears them. Guests are told apart by a cookie until accounts exist. Every pro and homeowner here is made up.
