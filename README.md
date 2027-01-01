# Golden Hour

**An AI fraud-response service that five banks share, built to freeze stolen money before it is cashed out.**

RUET CSE Fest 2K27 · Byte City AI Hackathon · Mission 02 (onsite final, 1 January 2027)

> **Status: in development.** This README describes the design. Items in the [checklist](#build-checklist) are ticked only once they work in the deployed version.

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

**Two models, chosen by difficulty.**

| Work | Handled by |
|---|---|
| Understanding messages, spam, ordinary questions, replies, reports | `gemini-3.5-flash-lite` |
| Scanned PDFs, theft decisions, extracting rules from bank documents | `gemini-3.8-flash` |
| Lookups, amounts, permissions, final check before a freeze | Code |

**Honest when unsure.** If proof is weak, the service asks the caller for a specific item and records what it was unsure about. It doesn't freeze on a guess.

**Options we rejected**

- *A local model:* a risk for Bangla, scanned PDFs, speed and online hosting.
- *The stronger model for everything:* higher cost for simple work that doesn't need it.
- *An officer approving each freeze:* too slow, and the mission requires the AI to act by itself.

## When things go wrong

| Situation | Response |
|---|---|
| The same event arrives twice | Process it once |
| A bank doesn't answer | Check whether the freeze happened before retrying |
| A bank rejects a freeze | Read the reason, correct the request, try again |
| Several people report one theft | Link them to one case |
| The backend restarts mid-run | Resume from the database and catch up on missed events |
| A bank changes a rule mid-run | Use the new document for that run and reconfirm freezes if needed |
| An innocent person is frozen | Verify the owner, review the evidence, release |

## Front end

| Admin panel | Bank portal |
|---|---|
| Sign in | Sign up, wait for approval, sign in |
| Approve and suspend banks | See cases and freezes that involve the bank |
| See activity and failures across banks | Follow a case step by step, with reasons and evidence |
| See LLM cost, in total and per case | Add, replace and remove the bank's notices |

Each bank sees only what concerns it, and the server enforces this. For example, the bank receiving stolen money sees the incoming transfer and the freeze, but not the victim's phone number or other transactions.

## Build checklist

- [ ] Event API: answers `200` at once, removes duplicates, works in the background
- [ ] Message understanding, including scanned PDFs
- [ ] Transfer tracing across banks
- [ ] Bank document lookup and freeze requests
- [ ] Release, refusal and ordinary questions
- [ ] Recovery after a restart
- [ ] Case records with steps, reasons, doubts and LLM cost
- [ ] Admin panel
- [ ] Bank portal with server-side access control
- [ ] Live deployment

Optional tasks:

- [ ] Linked cases
- [ ] Money map
- [ ] Officer corrections
- [ ] Private logs

## Configuration

Planned environment variables. Keep real values out of Git.

| Variable | Meaning |
|---|---|
| `CITY_URL` | Test Runner (`http://localhost:12027`) or Evaluator URL |
| `CITY_KEY` | Key for that server, sent as `Authorization: Bearer <key>` |
| `GEMINI_API_KEY` | Key for the Gemini API |
| `LLM_FAST` | `gemini-3.5-flash-lite` |
| `LLM_STRONG` | `gemini-3.8-flash` |

## Run the Test Runner

```bash
docker pull naim145/byte-city-test-runner
docker run --rm -p 127.0.0.1:12027:12027 --add-host=host.docker.internal:host-gateway naim145/byte-city-test-runner
```

1. Open `http://localhost:12027` and register the team.
2. Set the event address to `http://host.docker.internal:<port>/events`. The backend must listen on `0.0.0.0`.
3. Set `CITY_KEY` to the key shown, press **Check connection**, and start `test-1`.

The API docs are at `http://localhost:12027/docs`.

## Run the project

<!-- TODO: add when the code is in the repository: install, start, stop and restart commands -->
To be added with the code.

## Deployment

<!-- TODO: add the event API URL and front-end URL. Never put passwords here. -->
To be added after deployment.

## Known limits

- The LLM can misread unclear Banglish. Code checks and follow-up requests reduce the harm but don't remove it.
- Money can still move while the service waits for proof or a bank's answer.
- Our part ends with the freeze. Returning money is the banks' work.
