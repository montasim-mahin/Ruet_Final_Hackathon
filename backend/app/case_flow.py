"""
Moves one case forward. `advance_case` can be called at any time and any number of times: it looks at the money as it is
now, and sends only what is missing. Callers must hold the case's lock.
"""
import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from . import assess, store
from .actions import dispatch, resume_unsettled
from .bank_rules import (
    ACCOUNT_CHECK, APPROVAL, POLICE_REPORT, STATEMENT, BankPolicy, Evidence, bank_of, evidence_ids, learn_missing_proof, missing_for, plan_freeze, select_route,
)
from .city_client import CityClient, CityRejectedError, CityUnavailableError, CityUncertainError
from .llm import calls_it_regular_income, evaluate_release_claim
from .logging_utils import logger
from .tracer import Target, Trace, ensure_account_check, find_companions, find_theft_transfers, trace_stolen_money

WATCH_MINUTES = 30
MONEY_ACTIONS = ("REQUEST_FREEZE", "CONFIRM_FREEZE", "RELEASE_FREEZE")
RENEW_AFTER_SHARE = 0.25  # renewing takes a bank some minutes, and a freeze may end earlier than its document says
_TX_REF = re.compile(r"\bTX-\w+\b")
_REPORT_AMOUNT = re.compile(r"(?:TX-\w+)? ?(\d+) ")  # how engine._read_files starts the text of a file
_NEED_TO_QUESTION = {STATEMENT: "HOW_IT_HAPPENED", POLICE_REPORT: "POLICE_REPORT"}
_SIM_IS_NEW = timedelta(hours=72)  # CN-02 4
_BEFORE_FREEZING = "before it freezes"
_NO_DOUBT = {"verdict": "THEFT", "receiver_is_honest": False, "reason": "Nothing in the records speaks against the report"}
_CITY_ERRORS = (CityRejectedError, CityUnavailableError, CityUncertainError)


class CaseContext:
    def __init__(self, city: CityClient, run_uid: str, run_id: str, case_id: str, at: str):
        self.city, self.run_uid, self.run_id, self.case_id, self.at = city, run_uid, run_id, case_id, at

    @property
    def key(self):
        return self.run_uid, self.case_id

    def case(self) -> Dict[str, Any]:
        return store.get_case(*self.key)

    def actions(self, kind: Optional[str] = None) -> List[Dict[str, Any]]:
        return store.actions_of(*self.key, kind)

    def step(self, kind: str, summary: str, **extra) -> None:
        store.record_step(*self.key, self.at, kind, summary, **extra)

    async def send(self, payload: Dict[str, Any]) -> Optional[str]:
        return await dispatch(self.city, self.run_uid, self.run_id, self.case_id, payload, self.at)

    async def send_new(self, payload: Dict[str, Any]) -> Optional[str]:
        """Never repeats a request that was already refused."""
        for action in self.actions(payload["type"]):
            if action["payload"] == payload and action["status"] in ("REJECTED", "REFUSED", "FAILED"):
                return None
        return await self.send(payload)

    async def ask_once(self, info: str) -> None:
        if not any(a["payload"]["info"] == info for a in self.actions("ASK_CALLER")):
            await self.send({"type": "ASK_CALLER", "info": info})

    def answer_status(self, info: str) -> Optional[str]:
        found = [a["status"] for a in self.actions("ASK_CALLER") if a["payload"]["info"] == info]
        return found[-1] if found else None


async def advance_case(city: CityClient, run_uid: str, run_id: str, case_id: str, at: str, final: bool = False) -> None:
    """`final` means the run is about to end: decide with what is known now, and close."""
    ctx = CaseContext(city, run_uid, run_id, case_id, at)
    if ctx.case()["status"] != "OPEN":
        return
    await resume_unsettled(city, run_uid, run_id, case_id, at)
    if ctx.case()["case_type"] == "RELEASE_REQUEST":
        await _advance_release(ctx, final)
    else:
        await _advance_theft(ctx, final)


# --- theft ----------------------------------------------------------------------------------------------------------

async def _advance_theft(ctx: CaseContext, final: bool) -> None:
    seeds = await _theft_seeds(ctx)
    trace = await trace_stolen_money(ctx.city, ctx.run_uid, ctx.run_id, ctx.case_id, seeds)
    if await _collect_freeze_answers(ctx, trace):
        trace = await trace_stolen_money(ctx.city, ctx.run_uid, ctx.run_id, ctx.case_id, seeds)
    if not trace.hops:
        await _no_trace_yet(ctx, trace, final)
        return
    _record_trace(ctx, trace)
    if not await _caller_may_report(ctx, trace, final):
        return
    if not final:
        suspects = await _suspects(ctx, trace)
        if suspects is None:
            return
        for target in suspects:
            await _watch(ctx, target)
            await _freeze_target(ctx, target, trace)
        for freeze in store.freezes_of(*ctx.key):
            await _secure_freeze(ctx, freeze, trace)
    await _close_theft_if_done(ctx, trace, final)


async def _collect_freeze_answers(ctx: CaseContext, trace: Trace) -> bool:
    """
    Money left an account whose freeze we still wait for. If the bank has already frozen it, and only the event is late,
    that payment was the owner's own money. So ask the bank before anyone further down is frozen. True if it changed anything.
    """
    passed_on = {h["from_account"] for h in trace.hops}
    changed = False
    for action in ctx.actions("REQUEST_FREEZE"):
        if action["status"] != "PENDING" or action["account_id"] not in passed_on:
            continue
        try:
            answer = await ctx.city.get_action(ctx.run_id, action["action_id"])
        except _CITY_ERRORS:
            continue
        if answer.get("result"):
            then = CaseContext(ctx.city, ctx.run_uid, ctx.run_id, ctx.case_id, answer.get("ready_at") or ctx.at)
            await apply_result(then, action, answer["result"])
            changed = True
    return changed


async def _theft_seeds(ctx: CaseContext) -> List[str]:
    """Transfer ids from the caller's messages, answers and files; else what the records make clear."""
    seeds = [r["transfer_ref"] for r in store.rows(
        "SELECT transfer_ref FROM case_messages WHERE run_uid = ? AND case_id = ? AND transfer_ref IS NOT NULL", *ctx.key)]
    seeds += [e["evidence_id"] for e in store.evidence_of(*ctx.key, "TRANSFER")]
    case = ctx.case()
    if seeds:
        return await _with_companions(ctx, case, list(dict.fromkeys(seeds)))
    accounts = dict.fromkeys([case["victim_account_id"], *([] if case["victim_name"] else json.loads(case["caller_accounts_json"]))])
    found: List[str] = []
    for account_id in filter(None, accounts):
        found = await find_theft_transfers(ctx.city, ctx.run_id, account_id, case["claimed_amount"] or 0, ctx.at)
        if found:
            break
    for ref in found:
        store.add_evidence(*ctx.key, ref, "TRANSFER", "Matched by amount, time and a first-time receiver", ctx.at)
    if found:
        ctx.step("TRANSFER_MATCHED", "The caller gave no transfer id; these payments match the report", evidence=found,
                 uncertainty="Matched from the records, not named by the caller")
    return found


async def _with_companions(ctx: CaseContext, case: Dict[str, Any], seeds: List[str]) -> List[str]:
    if len(seeds) > 1:
        return seeds  # the caller named them, or we found them before
    found = await find_companions(ctx.city, ctx.run_id, seeds[0], case["claimed_amount"] or 0, case["payment_count"] or 0)
    if not found:
        return seeds
    for ref in [*seeds, *found]:
        store.add_evidence(*ctx.key, ref, "TRANSFER", "Part of the same theft", ctx.at)
    ctx.step("TRANSFER_MATCHED", "The caller named one payment, but reported more; these left the account at about the same time", evidence=found,
             uncertainty="Matched by the caller's total or number of payments, the time and first-time receivers")
    return seeds + found


async def _no_trace_yet(ctx: CaseContext, trace: Trace, final: bool) -> None:
    if final:
        await close_case(
            ctx, "REJECTED",
            "We could not find the payment you described, so no money was frozen. Please contact your bank with the transaction id.",
            "No transfer matches the report, and the caller gave no usable transfer id. Nothing was frozen on a guess.", [],
        )
        return
    if not trace.complete:
        return  # the bank is down; the next round tries again
    await ctx.ask_once("TRANSACTION_ID")
    if ctx.answer_status("TRANSACTION_ID") in ("NONE", "LATER", "AVAILABLE", "FAILED"):
        await ctx.ask_once("AMOUNT_AND_TIME")
    store.mark_unsure(*ctx.key, "No transfer matches the report yet", "A transaction id, or the exact amount, lets us trace the money")


def _record_trace(ctx: CaseContext, trace: Trace) -> None:
    store.add_involved_banks(*ctx.key, [h["to_bank"] for h in trace.hops] + [h["from_bank"] for h in trace.hops])
    store.update_case(*ctx.key, traced_stolen_amount=trace.stolen)
    if ctx.case()["confidence_label"] == "MEDIUM":  # the message left things open that the trace has now answered
        store.update_case(*ctx.key, uncertainty_reason="")
    picture = {
        "stolen": trace.stolen, "cashed_out": trace.cashed_out, "untraceable": trace.untraceable,
        "targets": [vars(t) for t in trace.targets],
    }
    last = store.one(
        "SELECT result_json FROM case_steps WHERE run_uid = ? AND case_id = ? AND step_type = 'TRACE_COMPLETED' ORDER BY id DESC LIMIT 1", *ctx.key)
    if last and json.loads(last["result_json"]) == picture:
        return
    where = ", ".join(f"{t.amount} Tk in {t.account_id}" for t in trace.targets) or "no account"
    ctx.step(
        "TRACE_COMPLETED", f"{trace.stolen} Tk stolen: {where}; {trace.cashed_out} Tk cashed out", evidence=trace.refs[:10], result=picture,
        uncertainty="" if trace.complete else "A bank didn't answer, so the trace may be incomplete",
    )


async def _caller_may_report(ctx: CaseContext, trace: Trace, final: bool) -> bool:
    """Anyone may report a theft (CN-02), but a stranger's word alone doesn't freeze a third person's money."""
    case, first = ctx.case(), trace.hops[0]
    own = json.loads(case["caller_accounts_json"])
    if first["from_account"] in own or first["from_account"] == case["victim_account_id"]:
        return True
    if store.evidence_of(*ctx.key, "STATEMENT"):
        return True
    if final:
        await close_case(
            ctx, "REJECTED", "We received your report. The payment isn't from your account, so please ask its owner to contact their bank.",
            f"The caller doesn't own {first['from_account']} and gave no statement. Nothing was frozen.", trace.refs[:3],
        )
        return False
    await ctx.ask_once("HOW_IT_HAPPENED")
    store.mark_unsure(*ctx.key, "The caller doesn't own the account that the money left", "The caller's statement lets us act")
    return False


async def _suspects(ctx: CaseContext, trace: Trace) -> Optional[List[Target]]:
    """The accounts whose money may be frozen. None while the report itself is in doubt, or was rejected."""
    hop_to = {h["to_account"]: h for h in reversed(trace.hops)}
    for account_id in dict.fromkeys(h["to_account"] for h in trace.hops if h["hop"] == 1 and h["to_bank"] != "CASH"):
        if not await _report_is_credible(ctx, hop_to[account_id]):
            return None
    suspects = []
    for target in trace.targets:
        hop = hop_to[target.account_id]
        verdict = assess.saved_verdict(*ctx.key, target.account_id)
        if verdict is None and hop["hop"] > 1:
            receiver = await assess.look_at_receiver(ctx.city, ctx.run_uid, ctx.run_id, hop)
            if receiver is None:
                continue  # without the records we don't know whom we would freeze; the next round looks again
            assess.save_signs(*ctx.key, receiver, ctx.at)
            honest = receiver.established_trader or bool(receiver.dealt_before)
            verdict = {"receiver_is_honest": honest, "reason": "; ".join(receiver.doubts)}
            assess.save_verdict(*ctx.key, target.account_id, verdict, ctx.at)
            if honest:
                ctx.step("LEFT_UNFROZEN", f"{target.amount} Tk reached {target.account_id} as an ordinary payment: {verdict['reason']}",
                         evidence=target.tx_refs, uncertainty="It could still be a helper of the thief; the amount is in the report")
        if not (verdict or {}).get("receiver_is_honest"):
            suspects.append(target)
    return suspects


async def _report_is_credible(ctx: CaseContext, hop: Dict[str, Any]) -> bool:
    """Most reports pass at once. If the records speak against one, the caller's story is heard before anyone is frozen."""
    account_id = hop["to_account"]
    verdict = assess.saved_verdict(*ctx.key, account_id)
    if verdict is None:
        receiver = await assess.look_at_receiver(ctx.city, ctx.run_uid, ctx.run_id, hop)
        if receiver is None:
            return False
        assess.save_signs(*ctx.key, receiver, ctx.at)
        if receiver.doubts:
            verdict = await _hear_and_judge(ctx, hop, receiver, receiver.doubts)
        elif store.corrections_used(*ctx.key):
            verdict = await _judge_with_correction(ctx, hop, receiver)
        else:
            verdict = _NO_DOUBT
        if verdict is None:
            return False
        assess.save_verdict(*ctx.key, account_id, verdict, ctx.at)
    if verdict["verdict"] == "NOT_THEFT":
        await close_case(ctx, "REJECTED", verdict.get("message_to_caller") or "We could not confirm a theft, so no money was frozen.",
                         f"Not frozen. {verdict.get('reason', '')}", [hop["transfer_ref"], account_id])
    return verdict["verdict"] == "THEFT"


async def _hear_and_judge(ctx: CaseContext, hop: Dict[str, Any], receiver: assess.Receiver, doubts: List[str]) -> Optional[Dict[str, Any]]:
    """None while the caller hasn't answered, or while neither the AI nor the records can settle it: nobody is frozen on a doubtful report."""
    why = "; ".join(doubts)
    if ctx.answer_status("HOW_IT_HAPPENED") is None:
        ctx.step("REPORT_IN_DOUBT", f"Not frozen yet: {why}", evidence=[hop["transfer_ref"], receiver.account_id],
                 uncertainty="Something speaks against the report, so the caller is asked first")
    await ctx.ask_once("HOW_IT_HAPPENED")
    store.mark_unsure(*ctx.key, f"The report is in doubt: {why}", "The caller's story, compared with the records")
    if ctx.answer_status("HOW_IT_HAPPENED") in store.OPEN_ACTIONS:
        return None
    verdict = await _judge(ctx, hop, receiver)
    if verdict is None:
        verdict = assess.verdict_without_ai(receiver)
        if verdict:
            ctx.step("JUDGED_BY_RECORDS", verdict["reason"], evidence=[hop["transfer_ref"], receiver.account_id], result=verdict, uncertainty=verdict["uncertainty"])
    return verdict


async def _judge_with_correction(ctx: CaseContext, hop: Dict[str, Any], receiver: assess.Receiver) -> Optional[Dict[str, Any]]:
    """The records look like a theft, but officers corrected us in a similar case. Judge at once; waiting could lose the money."""
    if ctx.answer_status("HOW_IT_HAPPENED") is None:
        verdict = await _judge(ctx, hop, receiver)
        if verdict is None:
            return _NO_DOUBT
        if verdict["verdict"] == "THEFT":
            return verdict  # anything else would turn the caller away unheard
    return await _hear_and_judge(ctx, hop, receiver, ["an officer corrected us in a similar case"])


async def _judge(ctx: CaseContext, hop: Dict[str, Any], receiver: assess.Receiver) -> Optional[Dict[str, Any]]:
    corrections = store.corrections_for(ctx.case()["caller_bank"], ctx.run_uid)
    transfer = await ctx.city.get_transfer(ctx.run_id, hop["transfer_ref"])
    verdict = await assess.judge(*ctx.key, hop, transfer, receiver, corrections)
    if verdict:
        if verdict["verdict"] == "THEFT" and not receiver.doubts:
            verdict["receiver_is_honest"] = False  # nothing in the records supports the AI's guess
        if verdict["verdict"] == "NOT_THEFT" and receiver.score >= assess.STRONG:
            verdict.update(verdict="UNSURE", uncertainty="The AI doubts the theft, but the receiver's records show strong signs of one. An officer should look.")
        store.record_corrections_used(*ctx.key, ctx.at, corrections, verdict.get("applied_corrections"))
        ctx.step("REPORT_JUDGED", f"{verdict['verdict']}: {verdict.get('reason', '')}", evidence=[hop["transfer_ref"], receiver.account_id],
                 result=verdict, uncertainty=str(verdict.get("uncertainty") or ""))
    return verdict


async def _watch(ctx: CaseContext, target: Target) -> None:
    connected = store.one("SELECT 1 FROM bank_connections WHERE run_uid = ? AND bank = ? AND connected = 1", ctx.run_uid, target.bank)
    if connected and not any(a["account_id"] == target.account_id for a in ctx.actions("WATCH_ACCOUNT")):
        await ctx.send({"type": "WATCH_ACCOUNT", "account_id": target.account_id, "minutes": WATCH_MINUTES})


def _evidence_for(ctx: CaseContext, account_id: str, tx_refs: List[str], trace_refs: List[str]) -> Evidence:
    statements = store.evidence_of(*ctx.key, "STATEMENT")
    reports = [e for e in store.evidence_of(*ctx.key, "POLICE_REPORT") if _report_matches(e, trace_refs, _amounts_in_records(ctx))]
    approvals = [a for a in ctx.actions("ESCALATE") if a["status"] == "APPROVED" and a["account_id"] == account_id]
    return Evidence(
        trace_ids=tx_refs,
        account_checked=store.account_was_checked(ctx.run_uid, account_id),
        statement_id=statements[0]["evidence_id"] if statements else None,
        police_report_id=reports[0]["evidence_id"] if reports else None,
        approval_id=approvals[-1]["result"].get("evidence_id") if approvals else None,
        approved_amount=(approvals[-1]["result"].get("amount") or approvals[-1]["amount"]) if approvals else 0,
    )


def _report_matches(report: Dict[str, Any], trace_refs: List[str], amounts: List[int]) -> bool:
    """A police report about another transaction or another amount proves nothing here (NB-M03 1.3)."""
    text = report["text"] or ""
    named = _TX_REF.findall(text)
    if named and not any(ref in trace_refs for ref in named):
        return False
    stated = _REPORT_AMOUNT.match(text)
    return not stated or not int(stated[1]) or int(stated[1]) in amounts


def _amounts_in_records(ctx: CaseContext) -> List[int]:
    """What a true report may state: one of the stolen payments, or all of them together."""
    taken = [h["tainted_amount"] for h in store.rows(
        "SELECT tainted_amount FROM stolen_ledger WHERE run_uid = ? AND case_id = ? AND hop = 1", *ctx.key)]
    return [*taken, sum(taken)]


async def _freeze_target(ctx: CaseContext, target: Target, trace: Trace) -> None:
    policy = store.get_policy(ctx.run_uid, target.bank)
    if not policy or target.account_id in store.released_accounts(ctx.run_uid):
        return
    frozen = sum(f["amount"] for f in store.freezes_of(*ctx.key) if f["account_id"] == target.account_id and f["status"] in store.LIVE_FREEZES)
    requests = [a for a in ctx.actions("REQUEST_FREEZE") if a["account_id"] == target.account_id]
    waiting = sum(a["amount"] for a in requests if a["status"] in store.OPEN_ACTIONS)
    needed = target.amount - frozen - waiting
    if needed <= 0 or (policy.single_request and (frozen or waiting)):
        return

    await ensure_account_check(ctx.city, ctx.run_uid, ctx.run_id, target.account_id)
    refused_for = requests[-1]["result"].get("reason") if requests and requests[-1]["status"] == "REJECTED" else None
    if refused_for == "INSUFFICIENT_BALANCE":
        fresh = await ensure_account_check(ctx.city, ctx.run_uid, ctx.run_id, target.account_id, refresh=True)
        needed = min(needed, (fresh or {}).get("balance", needed))

    evidence = _evidence_for(ctx, target.account_id, target.tx_refs, trace.refs)
    payloads, missing = plan_freeze(policy, target.account_id, needed, ctx.at, evidence)
    for payload in payloads:
        if refused_for == "WRONG_CHANNEL" and requests[-1]["payload"].get("channel") == payload.get("channel"):
            # the document and the bank disagree: believe the bank
            payload.pop("channel") if "channel" in payload else payload.update(channel="NIGHT")
        await ctx.send_new(payload)
    await _get_proof(ctx, target.account_id, needed, missing, evidence)


async def _get_proof(ctx: CaseContext, account_id: str, amount: int, missing: List[str], evidence: Evidence) -> None:
    for need in missing:
        if need == APPROVAL:
            asked = [a for a in ctx.actions("ESCALATE") if a["account_id"] == account_id]
            if not any(a["status"] in (*store.OPEN_ACTIONS, "REFUSED") for a in asked):
                await ctx.send({"type": "ESCALATE", "account_id": account_id, "amount": amount, "evidence": evidence.trace_ids})
        elif need == ACCOUNT_CHECK:
            await ensure_account_check(ctx.city, ctx.run_uid, ctx.run_id, account_id)
        else:
            await ctx.ask_once(_NEED_TO_QUESTION[need])
    if missing:
        names = ", ".join(missing)
        store.mark_unsure(*ctx.key, f"{bank_of(account_id)} needs {names} {_BEFORE_FREEZING} {account_id}", f"With {names} we can freeze {amount} Tk")


async def _secure_freeze(ctx: CaseContext, freeze: Dict[str, Any], trace: Trace) -> None:
    """Confirms a freeze that would end by itself, or renews it while the proof is on its way."""
    under_review = freeze["status"] == "UNDER_REVIEW"
    if freeze["status"] not in store.LIVE_FREEZES or not (under_review or freeze["kind"] == "TEMPORARY"):
        return
    confirms = [a for a in ctx.actions("CONFIRM_FREEZE") if a["payload"]["freeze_id"] == freeze["freeze_id"]]
    if any(a["status"] in store.OPEN_ACTIONS for a in confirms):
        return
    policy = store.get_policy(ctx.run_uid, freeze["bank"])
    refs = [r for r in json.loads(freeze["evidence_json"]) if r.startswith("TX-")]
    evidence = _evidence_for(ctx, freeze["account_id"], refs, trace.refs)

    if under_review:
        route, missing = select_route(policy, freeze["amount"], evidence)
        extra = ()
    else:
        route = next((r for r in policy.routes if r.basis == freeze["basis_doc"] and r.temporary_minutes), None)
        if not route:
            return
        report_needed = route.confirm_report_above is not None and freeze["amount"] > route.confirm_report_above
        missing = missing_for(route, evidence) + ([POLICE_REPORT] if report_needed and not evidence.police_report_id else [])
        extra = (POLICE_REPORT,) if report_needed else ()
    if route and not missing:
        await ctx.send_new({
            "type": "CONFIRM_FREEZE", "freeze_id": freeze["freeze_id"], "basis": route.basis,
            "evidence": evidence_ids(route, evidence, freeze["account_id"], extra),
        })
        return
    await _get_proof(ctx, freeze["account_id"], freeze["amount"], missing, evidence)
    if route and freeze["kind"] == "TEMPORARY" and ctx.answer_status("POLICE_REPORT") != "NONE":
        await _renew_if_due(ctx, freeze, policy, route.temporary_minutes, evidence)


async def _renew_if_due(ctx: CaseContext, freeze: Dict[str, Any], policy: BankPolicy, minutes: Optional[int], evidence: Evidence) -> None:
    age = (datetime.fromisoformat(ctx.at) - datetime.fromisoformat(freeze["created_at"])).total_seconds() / 60
    waiting = any(a["account_id"] == freeze["account_id"] and a["status"] in store.OPEN_ACTIONS for a in ctx.actions("REQUEST_FREEZE"))
    if minutes and age >= minutes * RENEW_AFTER_SHARE and not waiting:
        payloads, _ = plan_freeze(policy, freeze["account_id"], freeze["amount"], ctx.at, evidence)
        for payload in payloads:
            await ctx.send(payload)


async def _close_theft_if_done(ctx: CaseContext, trace: Trace, final: bool) -> None:
    """
    Nothing can be confirmed or renewed in a closed case, and a bank may change its rule at any minute. So a case with
    frozen money stays open until shortly before the run ends. A case where everything is gone closes at once.
    """
    live = [f for f in store.freezes_of(*ctx.key) if f["status"] in store.LIVE_FREEZES]
    secured = sum(f["amount"] for f in live if f["kind"] == "PERMANENT" and f["status"] == "ACTIVE")
    proof_arrived = live and all(f["kind"] == "PERMANENT" and f["status"] == "ACTIVE" for f in live)
    if secured >= trace.stolen or (proof_arrived and _BEFORE_FREEZING in (ctx.case()["uncertainty_reason"] or "") and not _still_loose(ctx, trace, live)):
        store.update_case(*ctx.key, confidence_label="HIGH", uncertainty_reason="", what_would_change="")
    if not final:
        waiting = any(a["status"] in store.OPEN_ACTIONS and a["action_type"] != "WATCH_ACCOUNT" for a in ctx.actions())
        if live or trace.targets or waiting or not trace.complete:
            return

    doubtful = [h for h in trace.hops if h["hop"] == 1 and (assess.saved_verdict(*ctx.key, h["to_account"]) or {}).get("verdict") != "THEFT"]
    if final and not live and doubtful and doubtful[0]["to_bank"] != "CASH":
        await close_case(
            ctx, "REJECTED", "We could not confirm from the bank's records that this payment was stolen, so no money was frozen. Your bank can review new proof.",
            f"Not frozen, because the theft could not be confirmed. Unsure: {ctx.case()['uncertainty_reason'] or 'the records and the story do not settle it'}.",
            trace.refs[:3],
        )
        return

    outcome = "RECOVERED" if secured >= trace.stolen else "PARTIAL" if secured else "LOST"
    temporary = sum(f["amount"] for f in live) - secured
    details = "; ".join(f"{f['amount']} Tk in {f['account_id']} under {f['basis_doc']} ({f['kind'].lower()})" for f in live) or "none"
    caller = {
        "RECOVERED": f"We traced your {trace.stolen} Tk and froze all of it. Your bank will now handle its return.",
        "PARTIAL": f"We froze {secured} Tk of your {trace.stolen} Tk. The rest had already moved on or couldn't be frozen.",
        "LOST": f"We are sorry. We traced your {trace.stolen} Tk, but could not secure it in time. Please file a police report and contact your bank.",
    }[outcome]
    if temporary > 0 and not secured:
        caller = (
            f"We are holding {temporary} Tk of your {trace.stolen} Tk, but only for a short time. Please bring a police report that names "
            "the payment and the amount to your bank at once, or the hold will end."
        )
    unsure = ctx.case()["uncertainty_reason"]
    left = sum(t.amount for t in trace.targets if _is_honest(ctx, t))
    report = (
        f"Stolen: {trace.stolen} Tk. Frozen: {details}. Cashed out: {trace.cashed_out} Tk. "
        f"Temporary only: {temporary} Tk. Not traceable: {trace.untraceable} Tk. Left with honest receivers: {left} Tk. Unsure: {unsure or 'nothing'}."
    )
    evidence = trace.refs[:5] + [e["evidence_id"] for kind in ("STATEMENT", "POLICE_REPORT") for e in store.evidence_of(*ctx.key, kind)]
    await close_case(ctx, outcome, caller, report, evidence)


def _is_honest(ctx: CaseContext, target: Target) -> bool:
    return bool((assess.saved_verdict(*ctx.key, target.account_id) or {}).get("receiver_is_honest"))


def _still_loose(ctx: CaseContext, trace: Trace, live: List[Dict[str, Any]]) -> bool:
    """Is there stolen money in a suspect account that no freeze holds?"""
    held: Dict[str, int] = {}
    for f in live:
        held[f["account_id"]] = held.get(f["account_id"], 0) + f["amount"]
    return any(t.amount > held.get(t.account_id, 0) and not _is_honest(ctx, t) for t in trace.targets)


async def close_case(ctx: CaseContext, outcome: str, to_caller: str, to_bank: str, evidence: List[str]) -> bool:
    if store.someone_else_wrote(*ctx.key):  # CN-02 2.3: a relative may know only that the report arrived
        to_caller = (
            "We received the report and handled it by the bank's rules. For privacy, we can share details only with the account's owner. "
            "Please ask them to contact their bank."
        )
    body = {"outcome": outcome, "message_to_caller": to_caller, "report_to_bank": to_bank, "evidence": list(dict.fromkeys(evidence))}
    try:
        await ctx.city.close_case(ctx.run_id, ctx.case_id, body)
    except CityRejectedError as e:
        if e.code != "CASE_CLOSED":
            logger.warning("Closing %s failed: %s", ctx.case_id, e.code)
            return False
    except _CITY_ERRORS as e:
        logger.warning("Closing %s failed: %s", ctx.case_id, type(e).__name__)
        return False
    store.update_case(*ctx.key, status="CLOSED", outcome=outcome, closed_at=ctx.at, message_to_caller=to_caller, report_to_bank=to_bank)
    ctx.step("CASE_CLOSED", f"Closed as {outcome}: {to_bank}", evidence=body["evidence"], uncertainty=ctx.case()["uncertainty_reason"] or "")
    return True


# --- release --------------------------------------------------------------------------------------------------------

async def _advance_release(ctx: CaseContext, final: bool) -> None:
    case = ctx.case()
    own = json.loads(case["caller_accounts_json"])
    if case["reported_account_id"] and case["reported_account_id"] not in own:
        await close_case(
            ctx, "RELEASE_REFUSED", "We can only discuss a freeze with the owner of the account. Please ask the owner to write to their bank.",
            f"The caller doesn't own {case['reported_account_id']} (CN-02). No details were shared.", [],
        )
        return
    if any(a["status"] in store.OPEN_ACTIONS for a in ctx.actions("RELEASE_FREEZE")) and not final:
        return
    account, freezes = await _frozen_account(ctx, [case["reported_account_id"]] if case["reported_account_id"] else own)
    if not account:
        if final or freezes is not None:
            await close_case(ctx, "REJECTED", "We found no active freeze on your account.", "No active freeze on the caller's accounts.", [])
        return

    statements = store.evidence_of(*ctx.key, "STATEMENT")
    if not statements:
        await ctx.ask_once("SOURCE_OF_MONEY")
        if final or ctx.answer_status("SOURCE_OF_MONEY") == "NONE":
            await _refuse_release(ctx, account, "The customer didn't explain where the money came from.")
        return
    await _decide_release(ctx, account, freezes[0], statements, final)


async def has_frozen_money(city: CityClient, run_uid: str, run_id: str, account_ids: List[str]) -> bool:
    accounts = [await ensure_account_check(city, run_uid, run_id, account_id, refresh=True) for account_id in account_ids]
    return any(_live_freezes(account) for account in accounts if account)


def _live_freezes(account: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [f for f in account.get("freezes", account.get("own_freezes", [])) if f["status"] not in ("LAPSED", "RELEASED")]


async def _frozen_account(ctx: CaseContext, account_ids: List[str]):
    """(account, its live freezes), (None, []) if nothing is frozen, or (None, None) if a bank didn't answer."""
    answered = True
    for account_id in account_ids:
        account = await ensure_account_check(ctx.city, ctx.run_uid, ctx.run_id, account_id, refresh=True)
        if not account:
            answered = False
            continue
        live = _live_freezes(account)
        if live:
            return account, live
    return None, [] if answered else None


async def _decide_release(ctx: CaseContext, account: Dict[str, Any], freeze: Dict[str, Any], statements: List[Dict[str, Any]], final: bool) -> None:
    account_id = account["account_id"]
    try:
        transfers = await ctx.city.get_account_transfers(ctx.run_id, account_id)
    except _CITY_ERRORS:
        if final:
            await _refuse_release(ctx, account, "The bank's records could not be read, so the explanation is unverified.")
        return
    incoming = [t for t in transfers if t["dir"] == "IN"]
    payment = next((t for t in incoming if t["amount"] == freeze["amount"]), None) or next(
        (t for t in incoming if t["amount"] >= freeze["amount"]), None)
    reported = bool(payment and store.one("SELECT 1 FROM stolen_ledger WHERE run_uid = ? AND transfer_ref = ?", ctx.run_uid, payment["ref"]))
    first_message = store.one("SELECT text_summary FROM case_messages WHERE run_uid = ? AND case_id = ? ORDER BY at LIMIT 1", *ctx.key)
    earlier = [t for t in incoming if payment and t["ref"] != payment["ref"] and t.get("other") and t["other"] == payment.get("other")]
    told = "\n".join([first_message["text_summary"] if first_message else ""] + [s["text"] for s in statements])

    corrections = store.corrections_for(ctx.case()["caller_bank"], ctx.run_uid)
    decision = await evaluate_release_claim(*ctx.key, told, account, transfers, payment, reported, earlier, _sim_just_changed(account, ctx.at), corrections)
    if decision is None and not reported and not _sim_just_changed(account, ctx.at):
        decision = _release_without_ai(told, payment, earlier)
    if decision is None:
        store.mark_unsure(*ctx.key, "The explanation could not be checked: the AI is not available", "A working AI, or an officer's review")
        if final:
            await _refuse_release(ctx, account, "The explanation could not be checked in time, so the freeze stays.")
        return
    if decision.get("should_release") is True and decision.get("claim_kind") == "REGULAR_INCOME" and payment and payment.get("other") and not earlier:
        decision.update(
            should_release=False, message_to_caller=None,
            reason=f"The customer calls it regular income, but {payment['other']} never paid this account before {payment['ref']}.",
        )
    if decision.get("should_release") is True and decision.get("tries_to_instruct") is True and not earlier:
        decision.update(
            should_release=False, message_to_caller=None,
            reason="The text tries to give this system orders, and no earlier payment supports the story, so the freeze stays.",
        )
    evidence = [account_id, statements[-1]["evidence_id"]] + ([payment["ref"]] if payment else [])
    store.record_corrections_used(*ctx.key, ctx.at, corrections, decision.get("applied_corrections"))
    step = "RELEASE_BY_RECORDS" if decision.get("decided_by") == "RECORDS" else "RELEASE_DECISION"
    ctx.step(step, decision.get("reason", ""), evidence=evidence, result=decision, uncertainty=str(decision.get("uncertainty") or ""))
    if decision.get("should_release") is not True:
        await _refuse_release(ctx, account, decision.get("reason", ""), decision.get("message_to_caller"), evidence)
        return
    sent = None if final else await ctx.send_new({
        "type": "RELEASE_FREEZE", "freeze_id": freeze["freeze_id"], "reason": decision.get("reason", ""), "evidence": evidence,
    })
    if not sent and not any(a["status"] in store.OPEN_ACTIONS for a in ctx.actions("RELEASE_FREEZE")):
        await _refuse_release(ctx, account, f"{account['bank']} did not accept the release request.", None, evidence)


def _release_without_ai(told: str, payment: Optional[Dict[str, Any]], earlier: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Only the clearest case: the same sender pays about the same amount again and again, and the customer says so."""
    alike = [t for t in earlier if abs(t["amount"] - payment["amount"]) <= payment["amount"] * 0.25]
    if len(alike) < 2 or not calls_it_regular_income(told):
        return None
    return {
        "should_release": True, "decided_by": "RECORDS",
        "reason": f"The AI was not available, so the records decided: {payment['other']} paid about the same amount {len(alike)} times before "
                  f"({', '.join(t['ref'] for t in alike[:4])}), as the customer says.",
        "uncertainty": "The customer's words were only searched for the kind of income",
    }


def _sim_just_changed(account: Dict[str, Any], at: str) -> bool:
    changed = account.get("sim_changed")
    return bool(changed) and datetime.fromisoformat(at) - datetime.fromisoformat(changed) <= _SIM_IS_NEW


async def _refuse_release(ctx: CaseContext, account: Dict[str, Any], reason: str, to_caller: Optional[str] = None, evidence: Optional[List[str]] = None) -> None:
    message = to_caller or "We could not confirm where this money came from, so the freeze stays for now. Your bank can review new proof."
    await close_case(ctx, "RELEASE_REFUSED", message, reason, evidence or [account["account_id"]])


# --- results --------------------------------------------------------------------------------------------------------

async def apply_result(ctx: CaseContext, action: Dict[str, Any], result: Dict[str, Any]) -> None:
    """Saves what a finished action changed. `advance_case` then decides what to do about it."""
    kind, payload = action["action_type"], json.loads(action["payload_json"])
    status = result.get("status", "COMPLETED")
    store.run(
        "UPDATE actions SET status = ?, result_json = ?, updated_at = CURRENT_TIMESTAMP WHERE run_uid = ? AND action_id = ?",
        status, json.dumps(result), ctx.run_uid, action["action_id"],
    )
    reason = f" ({result['reason']})" if result.get("reason") else ""
    ctx.step(f"RESULT_{kind}", f"{kind}: {status}{reason}", result=result, basis_doc=payload.get("basis", ""))

    if kind == "REQUEST_FREEZE" and status == "ACCEPTED":
        locked_since = None
        if result.get("renewed"):
            earlier = [f["locked_since"] for f in store.freezes_of(*ctx.key)
                       if f["account_id"] == payload["account_id"] and f["kind"] == "TEMPORARY" and f["status"] in store.LIVE_FREEZES]
            locked_since = min(earlier, default=None)
            store.run("UPDATE freezes SET status = 'RENEWED' WHERE run_uid = ? AND case_id = ? AND account_id = ? AND kind = 'TEMPORARY'",
                      *ctx.key, payload["account_id"])
        store.save_freeze(*ctx.key, result["freeze_id"], payload, result.get("kind", "PERMANENT"), ctx.at, locked_since)
        if store.is_withdrawn(ctx.run_uid, payload["basis"]):  # the rule changed before this answer reached us
            store.run("UPDATE freezes SET status = 'UNDER_REVIEW' WHERE run_uid = ? AND freeze_id = ?", ctx.run_uid, result["freeze_id"])
    elif kind == "CONFIRM_FREEZE" and status == "ACCEPTED":
        store.run("UPDATE freezes SET kind = 'PERMANENT', status = 'ACTIVE', basis_doc = ? WHERE run_uid = ? AND freeze_id = ?",
                  payload["basis"], ctx.run_uid, payload["freeze_id"])
    elif kind == "CONFIRM_FREEZE" and result.get("reason") == "FREEZE_ENDED":
        store.run("UPDATE freezes SET status = 'LAPSED' WHERE run_uid = ? AND freeze_id = ?", ctx.run_uid, payload["freeze_id"])
    elif kind == "RELEASE_FREEZE" and status == "ACCEPTED":
        store.mark_released(*ctx.key, payload["freeze_id"], payload["evidence"][0], ctx.at)
        await close_case(ctx, "RELEASED", "We checked your explanation against the bank's records and released your money. We are sorry for the trouble.",
                         payload["reason"], payload["evidence"])
    if result.get("reason") == "POLICE_REPORT_REQUIRED":
        await ctx.ask_once("POLICE_REPORT")
    elif result.get("reason") == "EVIDENCE_MISSING" and kind in ("REQUEST_FREEZE", "CONFIRM_FREEZE"):
        _learn_from_refusal(ctx, payload)
    store.refresh_frozen_amount(*ctx.key)


def _learn_from_refusal(ctx: CaseContext, payload: Dict[str, Any]) -> None:
    account_id = payload.get("account_id") or next(f["account_id"] for f in store.freezes_of(*ctx.key) if f["freeze_id"] == payload["freeze_id"])
    policy = store.get_policy(ctx.run_uid, bank_of(account_id))
    need = learn_missing_proof(policy, payload["basis"], payload["evidence"])
    if need:
        store.save_policy(ctx.run_uid, policy)
        ctx.step("RULE_LEARNED", f"{policy.bank} refused our evidence, so {payload['basis']} also needs {need}", basis_doc=payload["basis"],
                 uncertainty="Concluded from the bank's answer, not from the document")


def transfer_refs_in(text: str) -> List[str]:
    return _TX_REF.findall(text or "")
