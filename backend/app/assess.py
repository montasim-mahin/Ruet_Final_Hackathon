"""
Is the receiver of a payment a thief's account, or an honest one?

Most thefts are frozen at once, because waiting loses the money (CN-02). But some records speak against a report: the two
accounts dealt with each other before, or the receiver is a long-running shop or agent. Those wait for the caller's
statement and a judgement (CN-03: a stolen payment doesn't make an honest shop's money stolen).
"""
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Dict, List, Optional

from . import store
from .city_client import CityClient, CityRejectedError, CityUnavailableError, CityUncertainError
from .llm import judge_theft_claim
from .tracer import ensure_account_check

_TRADING_TYPES = {"BUSINESS", "AGENT"}
_ESTABLISHED_AFTER = timedelta(days=365)
_MIN_MONTHS = 3
_TONIGHT = timedelta(hours=24)
_HISTORY_MAX_AGE = 60.0  # seconds; the tracer has usually just read the same list


@dataclass
class Receiver:
    account_id: str
    dealt_before: List[Dict[str, Any]] = field(default_factory=list)  # earlier payments between the same two accounts
    established_trader: bool = False
    profile: Dict[str, Any] = field(default_factory=dict)
    recent: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def doubts(self) -> List[str]:
        found = []
        if self.dealt_before:
            found.append(f"the two accounts dealt with each other {len(self.dealt_before)} time(s) before")
        if self.established_trader:
            found.append(f"{self.account_id} is a long-running {self.profile['type'].lower()} account with steady income")
        return found


async def look_at_receiver(city: CityClient, run_uid: str, run_id: str, hop: Dict[str, Any]) -> Optional[Receiver]:
    """None when a bank didn't answer."""
    sender, receiver, paid_at = hop["from_account"], hop["to_account"], datetime.fromisoformat(hop["at"])
    account = await ensure_account_check(city, run_uid, run_id, receiver)
    if not account:
        return None
    try:
        sent = await city.get_account_transfers(run_id, sender, max_age=_HISTORY_MAX_AGE) if sender != "CASH" else []
        received = await city.get_account_transfers(run_id, receiver, max_age=_HISTORY_MAX_AGE)
    except (CityRejectedError, CityUnavailableError, CityUncertainError):
        return None
    before = {
        t["ref"]: t
        for own, other in ((sent, receiver), (received, sender))
        for t in own
        if t.get("other") == other and paid_at - datetime.fromisoformat(t["at"]) > _TONIGHT
    }
    tonight_in = sum(t["amount"] for t in received if t["dir"] == "IN" and abs(paid_at - datetime.fromisoformat(t["at"])) <= _TONIGHT)
    return Receiver(
        receiver,
        dealt_before=sorted(before.values(), key=lambda t: t["at"]),
        established_trader=_is_established_trader(account, tonight_in, paid_at.date()),
        profile={k: account.get(k) for k in ("account_id", "bank", "type", "opened", "monthly")},
        recent=received[:25],
    )


def _is_established_trader(account: Dict[str, Any], tonight_in: int, today: date) -> bool:
    past = [m["in"] for m in account.get("monthly", []) if m["month"] < today.strftime("%Y-%m") and m["in"] > 0]
    return (
        account.get("type") in _TRADING_TYPES
        and today - date.fromisoformat(account["opened"]) >= _ESTABLISHED_AFTER
        and len(past) >= _MIN_MONTHS
        and tonight_in <= median(past)  # a shop that gets more in one night than in a month is no longer ordinary
    )


async def judge(
    run_uid: str, case_id: str, hop: Dict[str, Any], transfer: Dict[str, Any], receiver: Receiver, corrections: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Weighs the caller's words against the records. None when the AI isn't available."""
    messages = store.rows("SELECT text_summary FROM case_messages WHERE run_uid = ? AND case_id = ?", run_uid, case_id)
    statements = store.evidence_of(run_uid, case_id, "STATEMENT")
    files = store.evidence_of(run_uid, case_id, "FILE")
    return await judge_theft_claim(
        run_uid, case_id,
        told=[m["text_summary"] for m in messages] + [s["text"] for s in statements],
        records={
            "payment": {**transfer, "reported_as_stolen": hop["tainted_amount"]},
            "signs_against_the_report": receiver.doubts,
            "earlier_payments_between_them": receiver.dealt_before,
            "receiver": receiver.profile,
            "receivers_recent_transfers": receiver.recent,
            "files_from_caller": [f["text"] for f in files],
        },
        corrections=corrections,
    )


def saved_verdict(run_uid: str, case_id: str, account_id: str) -> Optional[Dict[str, Any]]:
    row = store.one(
        "SELECT text FROM case_evidence WHERE run_uid = ? AND case_id = ? AND evidence_id = ? AND kind = 'VERDICT'",
        run_uid, case_id, f"VERDICT-{account_id}",
    )
    return json.loads(row["text"]) if row else None


def save_verdict(run_uid: str, case_id: str, account_id: str, verdict: Dict[str, Any], at: str) -> None:
    store.add_evidence(run_uid, case_id, f"VERDICT-{account_id}", "VERDICT", json.dumps(verdict, ensure_ascii=False), at)
