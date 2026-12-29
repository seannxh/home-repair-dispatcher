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

To talk to the real AI, which costs money, stop the server with Ctrl+C and run these in the same terminal:

```
read -s ANTHROPIC_API_KEY               # paste your key and press Enter, nothing shows
export ANTHROPIC_API_KEY
.venv/bin/python -m uvicorn app.api:from_env --factory
```

The terminal then says "Real AI". Reload the page, and the practice mode box is gone. To go back to practice mode, run `unset ANTHROPIC_API_KEY` and start the server again. A key saved as a GitHub secret only works on GitHub, not on your computer. `DISPATCHER_MODEL` picks the model, and Haiku is the default.

While working on the page, run `npm run dev` in `web/` next to the server.

## Where things are

| File | What it does |
|---|---|
| `app/agent.py` | the loop: ask the model, run its tools, repeat |
| `app/tools.py` | what the agent may do |
| `app/store.py` | the database, and `confirm()`, the only way to book |
| `app/prompts.py` | the agent's instructions |
| `app/api.py` | the web server: start a chat, send a message, confirm a visit |
| `app/practice.py` | canned answers for trying the page with no key |
| `web/` | the React chat page |
| `evals/` | test cases, graders and the score sheet |

The agent has not been run on a real model yet, so there is no score. Chats and bookings live in memory, so a restart clears them. Guests are told apart by a cookie until accounts exist. Every pro and homeowner here is made up.
