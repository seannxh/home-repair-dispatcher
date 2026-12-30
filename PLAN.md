# AI home repair dispatcher: plan

A homeowner types "water under my sink". One agent works out the trade, asks a follow-up if it needs to, gives a rough price, finds a pro and sets up a visit. Nothing is booked until the homeowner says yes.

**You settled these on Dec 28:**

- **Build:** Python with FastAPI, React for the site, and one agent with all the tools. The agent and a simple chat page come first.
- **Launch:** Houston, plumbing only, licensed plumbers only. For the other five trades, the agent gives a rough price and says it can't book that yet.
- **Gas smell:** leave now and call for help. Never a booking.
- **Price range:** tight, like $150 to $250. $150 to $300 is too wide.
- **Questions:** one or two before a price, three at most for a hard problem.
- **Day, time and plumber:** the homeowner picks all three before a visit is held. When several plumbers are free, the page shows them all and the agent never picks for them.

## How it works

```
 Homeowner's message
         |
         v
 +----------------+  asks for   +-----------------------------+
 |   One agent    | ----------> |  Our server runs the tool   |
 | (Claude model) | <---------- |  and checks every request   |
 +----------------+   result    +-----------------------------+
         |                                    |
         v                                    v
 Reply + price card              Visit waiting for a yes
                                              |
                       homeowner says yes --> |  (the server checks this,
                                              v   the agent can't do it)
                                           Booked
```

An agent is a model in a loop. It asks for a tool, our code runs it, it reads the result, and it goes again until it can answer. Think of a new front desk hire with a phone list and a rule book: they can look things up and pencil you in, but only you can sign.

| Tool | What it may do | What it can't do |
|---|---|---|
| `get_price_range` | Look up a job in our price table | Make up a price |
| `find_pros` | List pros for a job with open times to pick from | See their private details |
| `propose_visit` | Hold a visit that waits for a yes | Book it, or hold a time the homeowner didn't pick |
| `not_home_repair` | Turn down anything that isn't a home repair | Answer it anyway |
| `flag_emergency` | Show fixed safety steps and block visits in that chat | Write its own safety advice |

## Data

- **users:** one sign-in table, with a role: homeowner or pro.
- **pros, services, hours:** each pro sets their own jobs, price ranges and open times. The database refuses a range that's too wide. Also a license status, blank for now.
- **conversations, messages:** the chat, plus which tools ran.
- **proposals:** a visit waiting for a yes. It runs out after a while.
- **bookings:** made only from a proposal with a yes. The database refuses two bookings for one pro at one time.

## How we score it

An eval is a practice test for the agent: a made-up message with a known right answer. Code checks the trade, the price, the emergencies and the booking rule. A second model grades only the fuzzy part, whether a follow-up question was good. That's called LLM as a judge.

There are 104 cases: 79 to practice on and 25 kept aside. The 25 work like a final exam. If you study from the final, the grade means nothing.

## First five pull requests

1. Test cases and scoring script.
2. The agent loop, its tools and the booking rule, tested with stand-in answers.
3. FastAPI chat endpoint and a simple React chat page.
4. First real scores, then prompt fixes, with before and after numbers.
5. Accounts for homeowners and pros, with pros setting services, prices and hours.

**Left out of version one:** payments, photos, license checks, texts, a pro's dashboard, extra-work estimates and real pros. Safety steps are in English only for now, and Houston will need Spanish early on.

## Choices still open

**1. What counts as the homeowner's yes?**
- A Confirm button: the agent can't fake it. Costs one tap.
- A typed "yes": feels smoother. Costs safety, because the model decides what counts as a yes.
- My pick: the button.

**2. Does the pro have to accept the job?**
- Instant: the homeowner gets a time right away. A pro can get a job they'd have turned down.
- Pro accepts first: safer for pros. The homeowner waits, and some leave.
- My pick: instant, since pros set their own hours and prices.

**3. Where does the first rough price come from?**
- Our price table: the same answer every time, easy to check. Someone has to keep it current.
- The model's own guess: covers any job. It can be wrong and sound sure.
- My pick: the table.

**4. Which Claude model?** Decide with scores, not guesses.
- Haiku 5.5: about $0.18 for a practice run.
- Sonnet 5.6: about $3.63 for the same run, 20 times the price. It may read messy messages better.
- My pick: start with Haiku and move up only if the score says so.

**5. How do people sign in?**
- Google only: no passwords to protect. Leaves out people without Google.
- Email and password too: everyone can join. More code and more risk.
- My pick: Google first.

## Your calls on what counts as right

- **A sparking outlet with no smoke:** I marked it as "call 911, no booking". The federal safety guide only says to stop using it and get an electrician soon.
- **A vague message, like "my sink is being weird":** I marked "ask first" as right and any guess as wrong.

## Prices

**The rule for any size of job:** the top is at most two thirds above the bottom. That's my reading of your $150 to $250 example, so change it if you meant something else.

**Your policy for pros:** a pro posts a range for each job and agrees at sign-up to stay inside it, however hard the job turns out. A pro reported for going outside gets a warning. This is only a plan for now, since there are no real pros.

**Which price the agent gives:** a rough one from our table first. Once a pro is picked, it switches to that pro's posted range, because that one is a promise.

**The catch:** published prices are much wider. Only 4 of the 44 are that tight, and in the middle one the top is 3 times the bottom. A Houston toilet repair runs $100 to $395, so our rough quote of $190 to $315 will miss some real bills. A pro who can't see the job first may also post high to stay safe.

**When a job turns out much bigger** (your rule, for a later version):

1. The pro sends a photo and a new amount. The AI may look at the photo.
2. The work goes ahead only if the homeowner agrees, and the pro does that work and is licensed for it.
3. If not, the job is canceled and the pro gets $50 for coming out.

**Still open:** does the homeowner pay that $50, and do they see it before they book?

## From demo to real users, in order

1. **A lawyer's look first:** who is responsible when a job goes wrong, plus terms and privacy. Average flat fee is about $1,100, and Texas bids run $500 to $2,450.
2. **A company:** a Texas LLC costs $300 to file. Ask the lawyer about insurance for the platform. I haven't priced that.
3. **License checks:** Texas law requires a license for paid plumbing in someone else's home, so hobbyists can't do it. Texas posts its plumber lists online, updated daily. The master plumber responsible for the work must carry at least $300,000 of liability insurance.
4. **Background checks:** from $29.99 per pro, plus court fees.
5. **Always-on hosting:** about $13 a month, $7 for the server and $6 for the database.
6. **Payments through Stripe Connect:** nothing for the platform if Stripe bills the pros for card fees. If you set the fees yourself, $2 a month per paid pro plus 0.25% and 25 cents per payout.
7. **A small pilot:** a few plumbers you've met, with a person watching every booking.

Nothing opens to real people until you say so.

Prices were read on Dec 28, 2026, at contractscounsel.com, sos.texas.gov, tsbpe.texas.gov, checkr.com, render.com, stripe.com and platform.claude.com. Get your own quotes before spending.
