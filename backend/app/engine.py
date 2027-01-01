"""
Takes events in, and gives each one to the case it belongs to.

Locks: a run's lock covers only the choice of a case for a message. A case's lock covers work on that case. LLM calls for
a new message hold no lock, so one slow answer never delays another victim.
"""
import asyncio
import json
from datetime import datetime, timedelta
from typing import Any, Coroutine, Dict, List, Optional

from . import case_flow, store
from .bank_rules import apply_rule_change
from .case_flow import CaseContext, advance_case, apply_result
from .city_client import CityClient, CityRejectedError
from .config import CITY_KEY, CITY_URL
from .llm import analyze_pdf_attachment, answer_question, attribute_usage, classify_message, extract_freeze_rule, read_amount, read_by_keywords
from .logging_utils import logger, scrub_pii

CLOSE_BEFORE_END = timedelta(minutes=4)  # city time
CLOSING_SECONDS = 25  # real time; on a fast clock the city minutes above are too short to close every case
LAST_CALL = timedelta(minutes=1.5)  # city time; until then a case may wait for a bank's answer about its money
LAST_CALL_SECONDS = 10
CHECK_EVERY = timedelta(minutes=4)  # city time
_EVENT_ATTEMPTS = 3
_DONE, _FAILED = 1, 2

_locks: Dict[Any, asyncio.Lock] = {}
_tasks: set = set()
_monitored: set = set()
_city: Optional[CityClient] = None
_test_cities: Dict[str, Any] = {}  # run_uid -> lab.LabCity


def city_client() -> CityClient:
    global _city
    if _city is None:
        _city = CityClient(CITY_URL, CITY_KEY)
    return _city


def city_for(run_uid: str) -> Any:
    """The city a run belongs to: Byte City itself, or the simulated one of a test in the portal."""
    return _test_cities.get(run_uid) or city_client()


def use_test_city(run_uid: str, city: Any) -> None:
    _test_cities[run_uid] = city


def forget_test_city(run_uid: str) -> None:
    _test_cities.pop(run_uid, None)


def _lock(*key) -> asyncio.Lock:
    return _locks.setdefault(key, asyncio.Lock())


def spawn(work: Coroutine) -> None:
    """A background task that is neither garbage collected nor allowed to fail in silence."""

    def finished(task: asyncio.Task) -> None:
        _tasks.discard(task)
        if not task.cancelled() and task.exception():
            logger.error("Background task failed: %s", repr(task.exception()))

    task = asyncio.create_task(work)
    _tasks.add(task)
    task.add_done_callback(finished)


# --- events in ------------------------------------------------------------------------------------------------------

def accept_event(ev: Dict[str, Any]) -> None:
    """Saves the event, then starts the work. Called before we answer 200, so an accepted event is never lost."""
    if ev["kind"] == "CONNECTION_CHECK":
        return
    run_uid = _resolve_run(ev)
    if save_event(run_uid, ev):
        spawn(process_event(run_uid, ev))


def save_event(run_uid: str, ev: Dict[str, Any]) -> bool:
    """False when we already have this event."""
    if store.one("SELECT 1 FROM events WHERE run_uid = ? AND n = ?", run_uid, ev["n"]):
        return False
    store.run(
        "INSERT INTO events (run_uid, n, kind, at, payload_json, processed) VALUES (?, ?, ?, ?, ?, 0)",
        run_uid, ev["n"], ev["kind"], ev["at"], json.dumps(ev, ensure_ascii=False),
    )
    return True


def _resolve_run(ev: Dict[str, Any]) -> str:
    """
    A new Test Runner, and the Evaluator, count from R-1 again. Event numbers alone can't show that, because events can
    arrive twice or out of order. A different event under a number we already have does, and so does a bank joining a
    run that has ended.
    """
    run_id = ev["run_id"]
    latest = store.one("SELECT * FROM runs WHERE city_url = ? AND run_id = ? ORDER BY epoch DESC LIMIT 1", CITY_URL, run_id)
    if latest:
        known = store.one("SELECT payload_json FROM events WHERE run_uid = ? AND n = ?", latest["run_uid"], ev["n"])
        same_run = json.loads(known["payload_json"]) == ev if known else not (latest["status"] == "ENDED" and ev["kind"] == "BANK_JOINED")
        if same_run:
            return latest["run_uid"]
    epoch = latest["epoch"] + 1 if latest else 1
    run_uid = f"{CITY_URL}::{run_id}::{epoch}"
    store.run(
        "INSERT INTO runs (run_uid, city_url, run_id, epoch, status) VALUES (?, ?, ?, ?, 'CONNECTING')", run_uid, CITY_URL, run_id, epoch)
    return run_uid


async def process_event(run_uid: str, ev: Dict[str, Any]) -> None:
    handler = _HANDLERS.get(ev["kind"])
    state = _DONE
    for attempt in range(1, _EVENT_ATTEMPTS + 1):
        try:
            if handler:
                await handler(run_uid, ev)
            state = _DONE
            break
        except Exception as e:
            state = _FAILED
            if isinstance(e, CityRejectedError) and e.code == "RUN_FINISHED":
                logger.warning("Event %s %s came too late: the run has ended", ev["n"], ev["kind"])
                break
            logger.error("Event %s %s failed (attempt %s): %s", ev["n"], ev["kind"], attempt, repr(e))
            await asyncio.sleep(attempt * 2)
    store.run("UPDATE events SET processed = ? WHERE run_uid = ? AND n = ?", state, run_uid, ev["n"])
    store.run("UPDATE runs SET last_n = MAX(last_n, ?) WHERE run_uid = ?", ev["n"], run_uid)


async def _on_bank_joined(run_uid: str, ev: Dict[str, Any]) -> None:
    bank = ev["bank"]
    store.run("INSERT OR REPLACE INTO bank_connections (run_uid, bank, name, token, connected) VALUES (?, ?, ?, ?, 0)",
              run_uid, bank, ev.get("name", bank), ev["token"])
    await city_for(run_uid).connect_bank(ev["run_id"], bank, ev["token"])
    store.run("UPDATE bank_connections SET connected = 1 WHERE run_uid = ? AND bank = ?", run_uid, bank)
    logger.info("Connected bank %s for run %s", bank, run_uid)


async def _on_run_started(run_uid: str, ev: Dict[str, Any]) -> None:
    store.run("UPDATE runs SET status = 'RUNNING', starts_at = ?, ends_at = ?, seconds_per_minute = ? WHERE run_uid = ? AND status != 'ENDED'",
              ev["starts_at"], ev["ends_at"], ev["seconds_per_minute"], run_uid)
    spawn(monitor_run(run_uid))
    store.save_documents(run_uid, await city_for(run_uid).get_run_documents(ev["run_id"]))


async def _on_run_ended(run_uid: str, ev: Dict[str, Any]) -> None:
    store.run("UPDATE runs SET status = 'ENDED' WHERE run_uid = ?", run_uid)
    for case_id in store.open_case_ids(run_uid):
        store.record_step(run_uid, case_id, ev["at"], "RUN_ENDED", "The run ended before this case was closed",
                          uncertainty="The city accepts no changes after the end")


# --- messages -------------------------------------------------------------------------------------------------------

async def _on_message(run_uid: str, ev: Dict[str, Any]) -> None:
    run_id, msg_id, bank = ev["run_id"], ev["id"], ev["bank"]
    own = ev["customer"].get("accounts", [])
    corrections = store.corrections_for(bank, run_uid)
    frozen = store.frozen_among(run_uid, own)
    parsed = await classify_message(run_uid, msg_id, bank, ev["text"], corrections, frozen)
    if parsed.get("read_by") == "KEYWORDS" and not frozen and await case_flow.has_frozen_money(city_for(run_uid), run_uid, run_id, own):
        parsed = read_by_keywords(ev["text"], has_frozen_money=True)  # a freeze that the bank made without us
    intent = parsed.get("intent") or "THEFT_REPORT"
    tx_ref = ev.get("transfer_ref") or parsed.get("transfer_ref")
    store.run(
        """
        INSERT OR IGNORE INTO case_messages (run_uid, message_id, case_id, bank, customer_id, intent, text_summary, transfer_ref, attachments_json, at, understood_json)
        VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        run_uid, msg_id, bank, ev["customer"]["id"], intent, scrub_pii(ev["text"]), tx_ref, json.dumps(ev.get("attachments", [])), ev["at"],
        scrub_pii(json.dumps(parsed, ensure_ascii=False)),
    )

    if intent in ("GENERAL_QUESTION", "SPAM"):
        reply = await _reply_text(run_uid, ev, parsed, own)
        await city_for(run_uid).reply_message(run_id, msg_id, reply)
        store.run("UPDATE case_messages SET reply_text = ? WHERE run_uid = ? AND message_id = ?", scrub_pii(reply), run_uid, msg_id)
        return

    async with _lock("run", run_uid):
        case_id = await _case_for_message(run_uid, ev, parsed, intent, tx_ref)
    attribute_usage(run_uid, f"classify:{msg_id}", case_id)
    store.record_corrections_used(run_uid, case_id, ev["at"], corrections, parsed.get("applied_corrections"))

    if intent == "QUARREL_NOT_THEFT":
        async with _lock("case", run_uid, case_id):
            ctx = CaseContext(city_for(run_uid), run_uid, run_id, case_id, ev["at"])
            await case_flow.close_case(
                ctx, "REJECTED",
                "This looks like a disagreement about goods or delivery, not a theft, so we can't freeze the seller's money. "
                "Please use the bank's complaints process.",
                "A quarrel over goods or delivery is not theft. Nothing was frozen.", [tx_ref] if tx_ref else [],
            )
        return
    await _advance(run_uid, run_id, case_id, ev["at"])  # don't let a slow PDF delay the first freeze
    if ev.get("attachments"):
        await _read_files(run_uid, run_id, case_id, ev["attachments"], "", ev["at"])
        await _advance(run_uid, run_id, case_id, ev["at"])


async def _reply_text(run_uid: str, ev: Dict[str, Any], parsed: Dict[str, Any], own_accounts: List[str]) -> str:
    asked_about = parsed.get("reported_account_id")
    if parsed.get("asks_other_account_info") and asked_about and asked_about not in own_accounts:
        return (
            "For everyone's privacy we can't share details of another person's account. "
            "If money was stolen, please send us the transaction id and what happened."
        )
    bank = ev["bank"]
    notices = store.rows("SELECT title, content FROM bank_notices WHERE bank IN (?, 'CITY') ORDER BY id DESC", bank)
    return await answer_question(run_uid, ev["id"], bank, ev["text"], ev["at"], notices, store.announcements(run_uid, bank))


async def _case_for_message(run_uid: str, ev: Dict[str, Any], parsed: Dict[str, Any], intent: str, tx_ref: Optional[str]) -> str:
    """Several people may write about one theft. Different victims of the same criminal keep separate, linked cases."""
    run_id, msg_id, own = ev["run_id"], ev["id"], ev["customer"].get("accounts", [])
    assigned = store.one("SELECT case_id FROM case_messages WHERE run_uid = ? AND message_id = ?", run_uid, msg_id)["case_id"]
    if assigned:
        return assigned  # this event was interrupted before, for example by a restart
    victim_name = parsed.get("victim_name") if intent == "THEFT_REPORT" and not tx_ref else None
    victim = parsed.get("victim_account_id") or (own[0] if own and not victim_name else None)
    claimed = _whole_taka(parsed.get("claimed_amount"))

    case_id = None
    if intent == "THEFT_REPORT":
        case_id = _existing_theft_case(run_uid, tx_ref, victim) or _case_of_same_person(run_uid, ev["customer"], victim_name, claimed)
    if case_id:
        try:
            await city_for(run_uid).add_case_message(run_id, case_id, msg_id)
        except CityRejectedError as e:
            if e.code != "MESSAGE_IN_CASE":
                case_id = None
    if case_id:
        store.record_step(run_uid, case_id, ev["at"], "MERGED_CALLER", f"{msg_id} is about the same theft", evidence=[tx_ref] if tx_ref else [])
        if store.get_case(run_uid, case_id)["victim_account_id"] is None and victim:  # a relative wrote first, now the owner did
            store.update_case(run_uid, case_id, victim_account_id=victim, victim_name=None)
    else:
        case_id = await _open_case(run_uid, run_id, msg_id)
        store.run(
            """
            INSERT OR IGNORE INTO cases
            (run_uid, case_id, status, case_type, caller_customer_id, caller_bank, caller_accounts_json, victim_account_id, reported_account_id,
             claimed_amount, confidence_label, uncertainty_reason, what_would_change, involved_banks_json, victim_name, payment_count)
            VALUES (?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, 'MEDIUM', ?, ?, ?, ?, ?)
            """,
            run_uid, case_id, intent, ev["customer"]["id"], ev["bank"], json.dumps(own), victim, parsed.get("reported_account_id"),
            claimed, scrub_pii(str(parsed.get("uncertainty_notes") or "")),
            "The trace and the caller's evidence", json.dumps([ev["bank"]]), victim_name, _whole_taka(parsed.get("payment_count")),
        )
        store.record_step(run_uid, case_id, ev["at"], "CASE_OPENED", f"{intent}: {parsed.get('summary_en', '')}", result=parsed)
    store.run("UPDATE case_messages SET case_id = ? WHERE run_uid = ? AND message_id = ?", case_id, run_uid, msg_id)
    return case_id


def _existing_theft_case(run_uid: str, tx_ref: Optional[str], victim: Optional[str]) -> Optional[str]:
    if tx_ref:
        found = store.one(
            """
            SELECT c.case_id FROM cases c WHERE c.run_uid = ? AND c.status = 'OPEN' AND c.case_type = 'THEFT_REPORT' AND (
                EXISTS (SELECT 1 FROM case_messages m WHERE m.run_uid = c.run_uid AND m.case_id = c.case_id AND m.transfer_ref = ?)
                OR EXISTS (SELECT 1 FROM case_evidence e WHERE e.run_uid = c.run_uid AND e.case_id = c.case_id AND e.evidence_id = ?)
                OR EXISTS (SELECT 1 FROM stolen_ledger l WHERE l.run_uid = c.run_uid AND l.case_id = c.case_id AND l.transfer_ref = ?))
            """,
            run_uid, tx_ref, tx_ref, tx_ref,
        )
    else:
        found = store.one(
            "SELECT case_id FROM cases WHERE run_uid = ? AND status = 'OPEN' AND case_type = 'THEFT_REPORT' AND victim_account_id = ?",
            run_uid, victim,
        )
    return found["case_id"] if found else None


def _case_of_same_person(run_uid: str, writer: Dict[str, Any], victim_name: Optional[str], claimed: int) -> Optional[str]:
    """A relative often reports the same theft as the owner, before or after them, without a transfer id."""
    for case in store.rows("SELECT * FROM cases WHERE run_uid = ? AND status = 'OPEN' AND case_type = 'THEFT_REPORT'", run_uid):
        if not claimed or not case["claimed_amount"] or abs(claimed - case["claimed_amount"]) > claimed * 0.05:
            continue
        if victim_name:
            same = any(_same_name(victim_name, c.get("name")) for c in store.customers_of_case(run_uid, case["case_id"]))
        else:
            same = case["victim_account_id"] is None and _same_name(case["victim_name"], writer.get("name"))
        if same:
            return case["case_id"]
    return None


def _same_name(a: Optional[str], b: Optional[str]) -> bool:
    return bool(a and b) and " ".join(a.lower().split()) == " ".join(b.lower().split())


async def _open_case(run_uid: str, run_id: str, msg_id: str) -> str:
    try:
        return (await city_for(run_uid).open_case(run_id, [msg_id]))["case_id"]
    except CityRejectedError as e:
        if e.code != "MESSAGE_IN_CASE":
            raise
        run = await city_for(run_uid).get_run(run_id)  # an earlier attempt worked, but its answer was lost
        return next(c["case_id"] for c in run["cases"] if msg_id in c["message_ids"])


def _whole_taka(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


# --- answers and files ----------------------------------------------------------------------------------------------

async def _read_files(run_uid: str, run_id: str, case_id: str, files: List[Dict[str, Any]], info: str, at: str) -> None:
    for file in files:
        try:
            pdf = await city_for(run_uid).download_file(run_id, file["id"])
            facts = await analyze_pdf_attachment(run_uid, case_id, pdf, file.get("name", ""))
        except Exception as e:
            facts = {"doc_type": "UNREADABLE", "summary": f"Could not open the file ({type(e).__name__})"}
        # The caller sent it as the police report we asked for; if we can't read it, the bank still can
        is_report = facts.get("doc_type") == "POLICE_REPORT" or (info == "POLICE_REPORT" and facts.get("doc_type") == "UNREADABLE")
        text = f"{facts.get('tx_ref') or ''} {facts.get('amount') or ''} {facts.get('summary') or ''}"
        store.add_evidence(run_uid, case_id, file["id"], "POLICE_REPORT" if is_report else "FILE", text, at)
        store.record_step(run_uid, case_id, at, "PDF_ANALYZED", f"{facts.get('doc_type')}: {facts.get('summary', '')}", evidence=[file["id"]], result=facts)
        _learn(run_uid, case_id, f"{facts.get('tx_ref') or ''}", _whole_taka(facts.get("amount")), at)


def _learn(run_uid: str, case_id: str, text: str, amount: int, at: str) -> None:
    """Fills in only what the case is missing. What a caller says later doesn't replace what was traced."""
    case = store.get_case(run_uid, case_id)
    if not store.rows("SELECT 1 FROM case_messages WHERE run_uid = ? AND case_id = ? AND transfer_ref IS NOT NULL", run_uid, case_id):
        for ref in case_flow.transfer_refs_in(text):
            store.add_evidence(run_uid, case_id, ref, "TRANSFER", "Named by the caller", at)
    if amount and not case["claimed_amount"]:
        store.update_case(run_uid, case_id, claimed_amount=amount)


async def _take_answer(run_uid: str, run_id: str, case_id: str, info: str, answer: Dict[str, Any], at: str) -> None:
    text = answer.get("text") or ""
    store.add_evidence(run_uid, case_id, answer["evidence_id"], "STATEMENT", f"{info}: {text}", at)
    _learn(run_uid, case_id, text, read_amount(text) if info == "AMOUNT_AND_TIME" else 0, at)
    await _read_files(run_uid, run_id, case_id, answer.get("attachments") or [], info, at)


async def _on_caller_update(run_uid: str, ev: Dict[str, Any]) -> None:
    message = store.one("SELECT case_id FROM case_messages WHERE run_uid = ? AND message_id = ?", run_uid, ev["message_id"])
    if not message or not message["case_id"]:
        return
    case_id = message["case_id"]
    store.record_step(run_uid, case_id, ev["at"], "CALLER_UPDATE", f"The caller sent {ev['info']}", evidence=[ev["evidence_id"]])
    await _take_answer(run_uid, ev["run_id"], case_id, ev["info"], ev, ev["at"])
    await _advance(run_uid, ev["run_id"], case_id, ev["at"])


async def _on_action_result(run_uid: str, ev: Dict[str, Any]) -> None:
    action = await _find_action(run_uid, ev["action_id"])
    if not action:
        logger.warning("Result for unknown action %s; the next check will collect it", ev["action_id"])
        return
    await _finish_action(run_uid, ev["run_id"], action, ev["result"], ev["at"])
    await _advance(run_uid, ev["run_id"], action["case_id"], ev["at"])


async def _find_action(run_uid: str, action_id: str) -> Optional[Dict[str, Any]]:
    """On a fast clock the result can overtake our own record of the action."""
    for _ in range(10):
        action = store.one("SELECT * FROM actions WHERE run_uid = ? AND action_id = ?", run_uid, action_id)
        if action:
            return action
        await asyncio.sleep(0.3)
    return None


async def _finish_action(run_uid: str, run_id: str, action: Dict[str, Any], result: Dict[str, Any], at: str) -> None:
    case_id = action["case_id"]
    if action["action_type"] == "ASK_CALLER" and result.get("status") == "AVAILABLE":
        await _take_answer(run_uid, run_id, case_id, json.loads(action["payload_json"])["info"], result, at)
    async with _lock("case", run_uid, case_id):
        now = store.one("SELECT status FROM actions WHERE run_uid = ? AND action_id = ?", run_uid, action["action_id"])
        if now and now["status"] in store.OPEN_ACTIONS:
            await apply_result(CaseContext(city_for(run_uid), run_uid, run_id, case_id, at), action, result)


async def _on_transfer_seen(run_uid: str, ev: Dict[str, Any]) -> None:
    action = await _find_action(run_uid, ev["action_id"])
    if action and ev["transfer"]["dir"] == "OUT":  # the new trace decides how much of it is stolen
        await _advance(run_uid, ev["run_id"], action["case_id"], ev["at"])


async def _on_freeze_lapsed(run_uid: str, ev: Dict[str, Any]) -> None:
    freeze = store.one("SELECT * FROM freezes WHERE run_uid = ? AND freeze_id = ?", run_uid, ev["freeze_id"])
    if not freeze:
        return
    store.learn_freeze_duration(run_uid, freeze, ev["at"])
    store.run("UPDATE freezes SET status = 'LAPSED' WHERE run_uid = ? AND freeze_id = ? AND kind = 'TEMPORARY'", run_uid, ev["freeze_id"])
    store.refresh_frozen_amount(run_uid, freeze["case_id"])
    store.record_step(run_uid, freeze["case_id"], ev["at"], "FREEZE_LAPSED", f"The temporary freeze {ev['freeze_id']} ended")
    await _advance(run_uid, ev["run_id"], freeze["case_id"], ev["at"])


async def _on_rule_change(run_uid: str, ev: Dict[str, Any]) -> None:
    bank, withdrawn, document = ev["bank"], ev["withdrawn"], ev["document"]
    store.save_documents(run_uid, [document])
    store.run("UPDATE run_documents SET withdrawn = 1 WHERE run_uid = ? AND doc_id = ?", run_uid, withdrawn)
    policy = store.get_policy(run_uid, bank)
    if policy and document["issuer"] == bank:  # a bank's rules come only from that bank (CN-01)
        pdf = await city_for(run_uid).download_url(document["attachment"]["url"]) if document.get("attachment") else None
        extracted = await extract_freeze_rule(run_uid, document["title"], document.get("body") or "", pdf, policy.to_dict()["routes"])
        store.save_policy(run_uid, apply_rule_change(policy, withdrawn, document["id"], extracted))
        logger.info("Rule change at %s: %s replaces %s (read by AI: %s)", bank, document["id"], withdrawn, bool(extracted))
    for freeze_id in ev.get("freezes_under_review", []):
        freeze = store.one("SELECT case_id FROM freezes WHERE run_uid = ? AND freeze_id = ?", run_uid, freeze_id)
        if freeze:
            store.run("UPDATE freezes SET status = 'UNDER_REVIEW' WHERE run_uid = ? AND freeze_id = ?", run_uid, freeze_id)
            store.record_step(run_uid, freeze["case_id"], ev["at"], "RULE_CHANGE", f"{withdrawn} was replaced; {freeze_id} must be confirmed again",
                              basis_doc=document["id"])
    await advance_all(run_uid, ev["run_id"], ev["at"])


# --- moving cases forward -------------------------------------------------------------------------------------------

async def _advance(run_uid: str, run_id: str, case_id: str, at: str, final: bool = False) -> None:
    async with _lock("case", run_uid, case_id):
        await advance_case(city_for(run_uid), run_uid, run_id, case_id, at, final)


def _waits_for_bank(run_uid: str, case_id: str) -> bool:
    return any(a["status"] == "PENDING" and a["action_type"] in case_flow.MONEY_ACTIONS for a in store.actions_of(run_uid, case_id))


async def advance_all(run_uid: str, run_id: str, at: str, final: bool = False, last_call: bool = False) -> None:
    case_ids = store.open_case_ids(run_uid)
    if final and not last_call:
        case_ids = [c for c in case_ids if not _waits_for_bank(run_uid, c)]
    results = await asyncio.gather(*(_advance(run_uid, run_id, c, at, final) for c in case_ids), return_exceptions=True)
    for case_id, result in zip(case_ids, results):
        if isinstance(result, Exception):
            logger.error("Case %s could not advance: %s", case_id, repr(result))


async def _collect_missed_results(run_uid: str, run_id: str, at: str) -> None:
    for action in store.rows("SELECT * FROM actions WHERE run_uid = ? AND status = 'PENDING'", run_uid):
        ready_at = json.loads(action["result_json"]).get("ready_at")
        if ready_at and datetime.fromisoformat(ready_at) + timedelta(minutes=1) > datetime.fromisoformat(at):
            continue
        result = (await city_for(run_uid).get_action(run_id, action["action_id"]))["result"]
        if result:
            await _finish_action(run_uid, run_id, action, result, at)


async def monitor_run(run_uid: str) -> None:
    """Looks again at every open case now and then, so nothing depends on one event. Closes the cases before the end."""
    if run_uid in _monitored:
        return
    _monitored.add(run_uid)
    try:
        while True:
            run = store.one("SELECT * FROM runs WHERE run_uid = ?", run_uid)
            if run["status"] == "ENDED":
                return
            pause = CHECK_EVERY
            try:
                city_run = await city_for(run_uid).get_run(run["run_id"])
                if city_run["status"] == "ENDED":
                    return
                at = city_run["at"]
                remaining = datetime.fromisoformat(city_run["ends_at"]) - datetime.fromisoformat(at)
                per_second = timedelta(minutes=1 / (run["seconds_per_minute"] or 9))
                to_closing = remaining - max(CLOSE_BEFORE_END, CLOSING_SECONDS * per_second)
                to_last_call = remaining - max(LAST_CALL, LAST_CALL_SECONDS * per_second)
                final, last_call = to_closing <= timedelta(0), to_last_call <= timedelta(0)
                await _collect_missed_results(run_uid, run["run_id"], at)
                await advance_all(run_uid, run["run_id"], at, final, last_call)
                if last_call:
                    pause = timedelta(minutes=1)
                elif final:
                    pause = min(timedelta(minutes=1), to_last_call)
                else:
                    pause = min(CHECK_EVERY, to_closing)
            except Exception as e:
                logger.error("Check of run %s failed: %s", run_uid, repr(e))
                pause = timedelta(minutes=1)
            await asyncio.sleep(max(0.5, pause.total_seconds() / 60 * (run["seconds_per_minute"] or 9)))
    finally:
        _monitored.discard(run_uid)


async def catch_up_active_runs() -> None:
    """After a restart: finish the events we had saved, then take the ones we missed from the city's inbox."""
    newest: Dict[str, Dict[str, Any]] = {}
    for run in store.rows("SELECT * FROM runs WHERE city_url = ? ORDER BY epoch", CITY_URL):
        if run["run_id"] in newest:  # a later run took this id, so the older one is over
            _mark_ended(newest[run["run_id"]])
        newest[run["run_id"]] = run
    for run in newest.values():
        if run["status"] != "ENDED":
            await _catch_up(run)


def _mark_ended(run: Dict[str, Any]) -> None:
    store.run("UPDATE runs SET status = 'ENDED' WHERE run_uid = ?", run["run_uid"])


async def _catch_up(run: Dict[str, Any]) -> None:
    try:
        ended = (await city_client().get_run(run["run_id"]))["status"] == "ENDED"
        inbox = (await city_client().get_inbox(run["run_id"])).get("events", [])
    except CityRejectedError as e:
        if e.status == 404:  # an older city; its runs are gone
            _mark_ended(run)
        return
    except Exception as e:
        logger.error("Catch-up of %s failed: %s", run["run_uid"], repr(e))
        return
    if ended:  # nothing can be done in it any more
        _mark_ended(run)
        return
    for row in store.rows("SELECT payload_json FROM events WHERE run_uid = ? AND processed != ? ORDER BY n", run["run_uid"], _DONE):
        spawn(process_event(run["run_uid"], json.loads(row["payload_json"])))
    for ev in sorted(inbox, key=lambda e: e["n"]):
        accept_event(ev)
    if run["status"] == "RUNNING":
        spawn(monitor_run(run["run_uid"]))


_HANDLERS = {
    "BANK_JOINED": _on_bank_joined,
    "RUN_STARTED": _on_run_started,
    "MESSAGE": _on_message,
    "ACTION_RESULT": _on_action_result,
    "CALLER_UPDATE": _on_caller_update,
    "TRANSFER_SEEN": _on_transfer_seen,
    "FREEZE_LAPSED": _on_freeze_lapsed,
    "RULE_CHANGE": _on_rule_change,
    "RUN_ENDED": _on_run_ended,
}
