# AI home repair dispatcher

A homeowner describes a problem. One agent works out the trade, asks a question or two, gives a rough price and holds a visit with a plumber. The homeowner's tap is what books it.

Read [PLAN.md](PLAN.md) for the design and open choices, and [evals/README.md](evals/README.md) for the tests.

## Set up

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest              # free, no key needed
.venv/bin/python -m evals.run --agent oracle
```

## Where things are

| File | What it does |
|---|---|
| `app/agent.py` | the loop: ask the model, run its tools, repeat |
| `app/tools.py` | what the agent may do |
| `app/store.py` | the database, and `confirm()`, the only way to book |
| `app/prompts.py` | the agent's instructions |
| `evals/` | test cases, graders and the score sheet |

The agent has not been run on a real model yet, so there is no score. Every pro and homeowner here is made up.
