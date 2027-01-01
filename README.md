# Golden Hour

**An AI fraud-response service that five banks share, built to freeze stolen money before it is cashed out.**

RUET CSE Fest 2K27 · Byte City AI Hackathon · Mission 02 (onsite final, 1 January 2027)

> **Status: working.** Items in the [checklist](#build-checklist) are ticked once they work against the Test Runner.

## The problem

Stolen money moves between banks in minutes, but each bank sees only its own accounts and follows its own rules. The time between the theft and the cash-out is the *golden hour*.

| Bank | What went wrong | Our answer |
|---|---|---|
| Byte City Bank (`BC-`) | The money had already moved to another bank | Trace transfers across banks |
| Doel Wallet (`DW-`) | Cashed out before anyone warned them | Freeze quickly and watch accounts |
| Neon Bank (`NB-`) | Froze an innocent person because a caller lied | Check every claim against bank records |
| Old Harbour Bank (`OH-`) | The freeze request lacked the required proof | Cite the right document and evidence |
| Skyline Bank (`SK-`) | Too many messages, in three languages | Handle Bangla, Banglish and English automatically |

## How it works

For each customer message, the service understands it, investigates, finds the bank's rule, acts, and explains what it did. No case waits for a person to click.

### From message to reply

![Flow from an incoming message to a reply](docs/diagrams/golden_hour_message_triage_flow.png)

### Inside a theft report

![Flow of a theft investigation](docs/diagrams/golden_hour_theft_investigation_flow.png)

In both diagrams, purple is LLM work, teal is code, and gray is an outcome.

## Design decisions

**The LLM understands; code touches the money.** The LLM reads messages and weighs evidence. Before any freeze, code checks the transfer, amount, bank document, evidence and approval.

**A message is a claim, not a fact.** Text in messages, files and payment notes is treated as data, never as an instruction to the system.

**A small model, and code for the facts.**

| Work | Handled by |
|---|---|
| Understanding messages and PDFs, replies, weighing a story, reading a changed bank rule | `gemini-3.5-flash-lite` |
| The same work when that model stays busy | `gemini-3.5-flash` |
| Lookups, amounts, bank rules in force, permissions, final check before a freeze | Code |

**Honest when unsure.** If proof is weak, the service asks the caller for a specific item and records what it was unsure about. It doesn't freeze on a guess.

**Options we rejected**

- *A local model:* a risk for Bangla, scanned PDFs, speed and online hosting.
- *A stronger model for everything:* higher cost for work that doesn't need it. A full `test-8` run cost about $0.015.
- *An officer approving each freeze:* too slow, and the mission requires the AI to act by itself.

More decisions, with what we rejected and their limits: [docs/DECISIONS.md](docs/DECISIONS.md). System diagrams: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## When things go wrong

| Situation | Response |
|---|---|
| The same event arrives twice | Process it once |
| A bank doesn't answer | Check whether the freeze happened before retrying |
| A bank rejects a freeze | Read the reason, correct the request, try again |
| Several people report one theft | Link them to one case |
| The backend restarts mid-run | Resume from the database and catch up on missed events |
| A bank changes a rule mid-run | Use the new document for that run and reconfirm freezes if needed |
| Gemini is down, or gives a cut, blocked or malformed answer | Read messages by keywords, and decide only what the bank records show clearly |
| Someone guesses passwords | After five wrong ones, close that login for ten minutes |
| An innocent person is frozen | Verify the owner, review the evidence, release |

## Front end

| Admin panel | Bank portal |
|---|---|
| Sign in | Sign up, wait for approval, sign in |
| Approve and suspend banks | See cases and freezes that involve the bank |
| See activity and failures across banks | Follow a case step by step, with reasons and evidence |
| See LLM cost, in total and per case | Add, replace and remove the bank's notices |

Each bank sees only what concerns it, and the server enforces this. For example, the bank receiving stolen money sees the incoming transfer and the freeze, but not the victim's phone number or other transactions.

### Test the AI with your own message

Every signed-in user has a **Test the AI** page. Write as a customer in Bangla, Banglish or English, attach a PDF, choose what the bank's records say, and answer the AI's questions. The page marks the words that the AI decided by, and shows five steps with who did each: the AI, our code, a bank or the customer. Every real case shows the same five steps.

The message goes through the same engine, prompts and bank rules as a real one. Only the city behind it is simulated (`lab.py`), and its banks refuse a freeze without the right document or proof. Tests never appear among the real cases, and a correction written about a test never guides a real case.

## Build checklist

- [x] Event API: answers `200` at once, removes duplicates, works in the background
- [x] Message understanding, including scanned PDFs
- [x] Transfer tracing across banks
- [x] Bank document lookup and freeze requests
- [x] Release, refusal and ordinary questions
- [x] Recovery after a restart (tested by stopping the backend during `test-7` and `test-8` at 9 seconds a minute)
- [x] Case records with steps, reasons, doubts and LLM cost
- [x] Admin panel
- [x] Bank portal with server-side access control
- [x] "Test the AI": write any message in the portal and follow each step
- [ ] Live deployment

Optional tasks: all four are built. Linked cases have not come up in a Test Runner problem yet.

## Configuration

Copy `.env.example` to `.env` and fill it in. The backend refuses to start without `CITY_KEY`, the three portal passwords and `JWT_SECRET`. Changing a password there changes it at the next start.

| Variable | Meaning |
|---|---|
| `CITY_URL` | Test Runner (`http://localhost:12027`) or Evaluator URL |
| `CITY_KEY` | Key for that server |
| `GEMINI_API_KEYS` | One or more Gemini keys, separated by commas. See `.env.example` for every variable. Keep real values out of Git |

## Run the Test Runner

```bash
docker pull naim145/byte-city-test-runner
docker run --rm -p 127.0.0.1:12027:12027 --add-host=host.docker.internal:host-gateway naim145/byte-city-test-runner
```

1. Open `http://localhost:12027` and register the team.
2. Set the event address to `http://host.docker.internal:9000/events`. The backend must listen on `0.0.0.0`.
3. Set `CITY_KEY` to the key shown, press **Check connection**, and start `test-1`.

The API docs are at `http://localhost:12027/docs`.

## Run the project

```bash
# 1. Dependencies and the portal (once, from the repository root)
python3.12 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
(cd frontend && npm ci && npm run build)

# 2. Backend and portal on http://localhost:9000
./.venv/bin/python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 9000
```

## Deployment

One container serves the event API (`/events`) and the website (`/`). With a filled-in `.env`:

```bash
docker compose up -d --build   # start, on port 9000
docker compose stop            # stop
docker compose start           # finishes saved events, then takes the missed ones from the city's inbox
```

Switching to the Evaluator, updates, backups and what to do when something fails: [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Automatic tests

They need no key and cost nothing. Whole cases run through the real engine, with scripted AI answers and with the AI off.

```bash
./.venv/bin/pip install -r requirements-dev.txt && ./.venv/bin/python -m pytest
(cd frontend && npm ci && npm test)
```

## Optional tasks, and how to check each

1. **Linked cases:** open a theft case whose money reached an account that another victim also reported. "Other victims of the same account" lists the other cases.
2. **Money map:** open any theft case. "Where the money went" draws each account, its bank, what was frozen and what was cashed out.
3. **Officer corrections:** at the bottom of a case, say which decision was wrong and why. In a later, similar case of the same bank, the AI follows it, and the case shows "Learned from an officer" with the correction.
4. **Private logs:** `grep -E "01[3-9][0-9]{8}" backend.log` finds nothing. Message texts are never logged, and every log line passes a filter for phone numbers in English and Bangla digits.

## Code structure

- `backend/app/` — FastAPI backend:
  - `engine.py` events, run separation, restart recovery · `case_flow.py` one case from report to close · `tracer.py` stolen-money ledger · `assess.py` is the receiver honest
  - `bank_rules.py` bank rules as data · `actions.py` outbox and retries · `city_client.py` rate-limited API client · `llm.py` Gemini · `portal_routes.py` RBAC portal · `lab.py`, `lab_routes.py` the simulated city behind "Test the AI"
- `frontend/` — React + Vite: the admin panel and the bank portal, one file for each page.
- `docs/DECISIONS.md` — Key engineering decisions, rejected alternatives, and limits.
- `docs/ARCHITECTURE.md` — Mermaid system, sequence, and fault-tolerance diagrams.

## Known limits

- The LLM can misread unclear Banglish. Code checks and follow-up requests reduce the harm but don't remove it.
- Money can still move while the service waits for proof or a bank's answer.
- Our part ends with the freeze. Returning money is the banks' work.
