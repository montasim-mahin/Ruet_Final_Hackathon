# Engineering Decisions (`DECISIONS.md`)

1. **LLM Proposes, Deterministic Code Gates & Executes (Two-Key Freeze)**
   - *Choice:* Gemini parses unstructured Bangla/Banglish/English messages and scanned PDFs into structured JSON. Deterministic Python (`tracer.py` + `bank_rules.py`) traces money and enforces every bank's document rules (`BC-M04`, `DW-C11`, `NB-M03`, `NB-C14`, `OH-M05`, `OH-C07`, `SK-M01`).
   - *Rejected:* Giving the LLM direct `request_freeze` tool-calling power (vulnerable to prompt injection in messages/PDFs and arithmetic/rule hallucinations).
   - *Limit:* When a rule changes mid-run, Gemini reads the new document into fixed fields that code validates. If it can't, the old proof rules continue under the new document id, and the bank's rejection reasons guide the next step.

2. **Stolen-Money Ledger (Mixed-Money Protection)**
   - *Choice:* Track `tainted_amount = min(tx.amount, remaining_taint)` per hop in `stolen_ledger` so freezes only lock the stolen portion, never an innocent recipient's entire balance.
   - *Rejected:* Freezing the full account balance or full transfer amount without tracking prior hops.

3. **SQLite WAL Persistence + Outbox Pattern + Startup Catch-Up**
   - *Choice:* Every incoming event (`(run_uid, n)`), action intent (`INTENT` -> `PENDING`/`UNKNOWN`), and case step is persisted in SQLite WAL before/after City API calls. On restart, `catch_up_active_runs()` polls `GET /v1/runs/{run_id}/inbox`.
   - *Rejected:* In-memory queues (lost on Stop+Restart) or stateless serverless hosting (cannot handle background workflows or `5s` ACK guarantees).

4. **Epoch-Based Run Isolation (`R-1` Collision Prevention)**
   - *Choice:* Key all runs by `run_uid = f"{CITY_URL}::{run_id}::{epoch}"`. A new epoch starts only when an event number comes back with different content, or a bank joins a run that has ended. Events may arrive twice or out of order, so `n == 1` alone proves nothing.
   - *Rejected:* Keying by `run_id` alone (causes `R-1` from Test Runner and Evaluator to collide and drop events as duplicates).

5. **Bank-Specific Rule Enforcement & Authority Filtering (`CN-01`)**
   - *Choice:* Enforce `CN-01` valid issuers (`BCB`, `DOEL`, `NEON`, `OHB`, `SKY`, `CITY`), rejecting rogue documents like `FC-02` ("Byte City Fraud Control Council"). Enforce `DW-C11` splitting (`<= 50,000 Tk` per request) vs `BC-M04` no-splitting (`> 100,000 Tk` via `ESCALATE`), `OH-C07` `NIGHT` channel (`23:30-06:00`), and `NB-C14` temporary freezes.

6. **Privacy-First Logging (Optional: Private Logs)**
   - *Choice:* Never log raw customer message bodies; log only message IDs and PII-scrubbed summaries via `PIIScrubFilter` (redacting both English `01...` and Bangla `০১...` mobile numbers).

7. **What Each Bank May See (`CN-02`)**
   - *Choice:* The server decides on every request. The caller's own bank sees the whole case. Another bank in the trail sees the money's path, the freezes and the reasons, because it must review what was done to its accounts, but not the caller's identity, words or files. A bank outside the trail gets `403`, for reading and for corrections.
   - *Rejected:* Hiding fields only on the page, and hiding the whole case from the second bank (it couldn't explain a freeze to its customer).
   - *Limit:* The reason for a decision may mention a payment note from the caller's bank.

8. **Transparent LLM Cost Accounting**
   - *Choice:* Every Gemini call logs `prompt_tokens`, `candidates_tokens`, and `thoughts_tokens` into `llm_usage` and rolls up into `cases.llm_cost_usd` and Admin total cost.

9. **Cases With Frozen Money Close Shortly Before the Run Ends**
   - *Choice:* A closed case accepts no more actions, and a bank can withdraw a rule at any minute. So a case with a live freeze stays open until 4 city minutes before the end (1.5 if a bank still owes an answer about the money); a case where everything was cashed out closes at once.
   - *Rejected:* Closing on the first accepted freeze (a later rule change could not be confirmed), and closing on `RUN_ENDED` (the city answers `409 RUN_FINISHED`).
   - *Limit:* If an organizer stops a run early, these cases are still open.

10. **One Idempotent `advance_case` Instead of Event-Specific Reactions**
   - *Choice:* Every event, and a check every 4 city minutes, retraces the money and sends only what is missing. A lost event, a timeout or a restart needs no special path.
   - *Rejected:* A lock for the whole run (one slow LLM answer delayed every victim), and no lock at all (duplicate freezes and `429 SLOW_DOWN`). Each case has its own lock, and all requests share one 8-per-second limiter in which writes go first.

11. **Check the Receiver Before Freezing**
   - *Choice:* Code compares the two accounts' history and the receiver's age, type and income. With nothing against the report, we freeze at once. If they dealt with each other before, or the receiver is a long-running shop, the caller is asked first and Gemini weighs the story against the records. Further along the trail, an ordinary payment to such an account is left unfrozen and reported.
   - *Rejected:* Asking Gemini about every report (slower and costlier for clear thefts), and trusting every report (a caller can get an honest shop frozen after a purchase).
   - *Limit:* A thief who uses an old shop account, or someone the victim paid before, is frozen some minutes later. Without the AI, a doubtful report freezes nobody.

12. **When the Bank Refuses, Believe the Bank**
   - *Choice:* If a bank answers `EVIDENCE_MISSING`, our reading of its document was incomplete. We add the most likely missing proof to that rule for the rest of the run, get it, and ask again. The case shows this as learned from the refusal.
   - *Rejected:* Repeating the same request, or giving up after one refusal.
   - *Limit:* Each wrong guess costs a few city minutes.

13. **Officer Corrections Guide, They Don't Command**
   - *Choice:* Gemini gets the bank's latest corrections with the cases they were about, and names the ones it followed; the case shows them. A correction on a theft report makes the system judge the report before it freezes, even if the records look clear. It never rejects a caller before hearing them.
   - *Rejected:* Turning a correction into a fixed rule (one officer's note could block every freeze).
   - *Limit:* Only the newest 8 corrections are considered, and the AI decides what counts as similar.

14. **Questions Are Answered Only From Published Texts**
   - *Choice:* A second, small Gemini call gets the bank's portal notices and its public announcements. Portal notices win. If the texts don't answer, the reply says so.
   - *Rejected:* Sending all 97 documents with every message (about ten times the cost), and letting the model guess opening hours.

15. **One Theft, Several Payments or Several Callers**
   - *Choice:* When the caller names one payment but reports a larger total, or says "twice", we add the other payments to first-time receivers from the same half hour, only if they explain the caller's own number. A relative who names the account's owner and the same amount joins the owner's case, and is told only that the report was received (`CN-02` 2.3).
   - *Rejected:* Freezing every unusual payment of that night. Some of them are the customer's own.
   - *Limit:* If the caller gives no total and no count, only the named payment is followed.

16. **Regular Income Needs a Regular Sender (`NB-M03` 2.2)**
   - *Choice:* Gemini reads the explanation, but code checks the fact: if the customer calls frozen money a salary or other regular income, the same sender must have paid this account before. Otherwise the freeze stays.
   - *Rejected:* Leaving it to the model. In our tests it answered the same message differently in two runs.
   - *Limit:* An honest employee whose employer just changed banks must show proof to an officer.

17. **Renew Temporary Freezes Early**
   - *Choice:* Renew after a quarter of the time in the document. If a freeze ends earlier than its document says, the real time is used for the rest of the run.
   - *Rejected:* Trusting the document: one freeze ended after 20 minutes instead of 30, and the money was free for six minutes.
   - *Limit:* A few more requests for each temporary freeze.
