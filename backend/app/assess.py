"""
Is the receiver of a payment a thief's account, or an honest one?

Most thefts are frozen at once, because waiting loses the money (CN-02). But some records speak against a report: the two
accounts dealt with each other before, or the receiver is a long-running shop or agent. Those wait for the caller's
statement and a judgement (CN-03: a stolen payment doesn't make an honest shop's money stolen).

Every receiver also gets a score from signs in the records. Officers see it with its reasons, the AI gets it as a fact, and
it decides only when the AI can't. A low score is no proof of honesty: a small theft into an ordinary account shows no signs.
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
_SOON = timedelta(hours=1)
_SIM_IS_RECENT = timedelta(days=7)
_MANY_SENDERS = 3
STRONG, SOME = 3.0, 1.5  # from this score on
_HISTORY_MAX_AGE = 60.0  # seconds; the tracer has usually just read the same list


@dataclass
class Receiver:
    account_id: str
    dealt_before: List[Dict[str, Any]] = field(default_factory=list)  # earlier payments between the same two accounts
    established_trader: bool = False
    profile: Dict[str, Any] = field(default_factory=dict)
    recent: List[Dict[str, Any]] = field(default_factory=list)

    signs: List[Dict[str, Any]] = field(default_factory=list)  # {"points", "text"}

    @property
    def score(self) -> float:
        return sum(s["points"] for s in self.signs)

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
    found = Receiver(
        receiver,
        dealt_before=sorted(before.values(), key=lambda t: t["at"]),
        established_trader=_is_established_trader(account, tonight_in, paid_at.date()),
        profile={k: account.get(k) for k in ("account_id", "bank", "type", "opened", "monthly")},
        recent=received[:25],
    )
    found.signs = _signs(found, account, received, hop, tonight_in, paid_at)
    return found


def _signs(receiver: Receiver, account: Dict[str, Any], transfers: List[Dict[str, Any]], hop: Dict[str, Any], tonight_in: int, paid_at: datetime) -> List[Dict[str, Any]]:
    """
    The weights come from the accounts of our Test Runner runs. Every thief got 1.6 to 10 times a normal month's income in a
    day; no honest account got half of it. Several new senders in a day are normal for a shop, and a young account says nothing.
    """
    signs: List[Dict[str, Any]] = []

    def sign(points: float, text: str) -> None:
        signs.append({"points": points, "text": text})

    normal = _normal_month(account, paid_at.date())
    if normal and tonight_in >= normal:
        times = tonight_in / normal
        sign(3 if times >= 1.5 else 2, f"Got {times:.1f} times its normal income of a month within 24 hours")
    passed_on = sum(t["amount"] for t in transfers if t["dir"] == "OUT" and timedelta(0) <= datetime.fromisoformat(t["at"]) - paid_at <= _SOON)
    share = min(1.0, passed_on / hop["tainted_amount"]) if hop["tainted_amount"] else 0
    if share >= 0.5:
        sign(2, f"Sent on {share:.0%} of the amount within an hour")
    changed = account.get("sim_changed")
    if changed and timedelta(0) <= paid_at - datetime.fromisoformat(changed) <= _SIM_IS_RECENT:
        sign(1, "Its SIM was changed in the last 7 days")
    senders = _new_senders(transfers, paid_at)
    if account.get("type") not in _TRADING_TYPES and senders >= _MANY_SENDERS:
        sign(1, f"{senders} senders who never paid this personal account before, within 24 hours")
    if receiver.established_trader:
        sign(-2, f"A long-running {account['type'].lower()} account with steady income")
    if receiver.dealt_before:
        sign(-1.5, f"Dealt with the sender {len(receiver.dealt_before)} time(s) before")
    return signs


def _new_senders(transfers: List[Dict[str, Any]], paid_at: datetime) -> int:
    tonight, earlier = set(), set()
    for t in transfers:
        if t["dir"] != "IN":
            continue
        age = paid_at - datetime.fromisoformat(t["at"])
        if age > _TONIGHT:
            earlier.add(t.get("other"))
        elif abs(age) <= _TONIGHT and not t.get("dealt_before"):  # a bank that isn't connected gives this instead of the name
            tonight.add(t.get("other") or t["ref"])
    return len(tonight - earlier)


def _normal_month(account: Dict[str, Any], today: date) -> float:
    past = _past_income(account, today)
    return median(past) if past else 0


def _past_income(account: Dict[str, Any], today: date) -> List[int]:
    return [m["in"] for m in account.get("monthly", []) if m["month"] < today.strftime("%Y-%m") and m["in"] > 0]


def _is_established_trader(account: Dict[str, Any], tonight_in: int, today: date) -> bool:
    past = _past_income(account, today)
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
            "signs_in_the_receivers_records": [s["text"] for s in receiver.signs if s["points"] > 0],
            "earlier_payments_between_them": receiver.dealt_before,
            "receiver": receiver.profile,
            "receivers_recent_transfers": receiver.recent,
            "files_from_caller": [f["text"] for f in files],
        },
        corrections=corrections,
    )


def verdict_without_ai(receiver: Receiver) -> Optional[Dict[str, Any]]:
    """Only strong signs are enough to act on alone. Otherwise nobody is frozen, and the AI is asked again until the end."""
    if receiver.score < STRONG or receiver.established_trader:
        return None
    why = "; ".join(s["text"] for s in receiver.signs if s["points"] > 0)
    return {"verdict": "THEFT", "receiver_is_honest": False, "reason": f"The AI was not available, so the records decided: {why}", "decided_by": "RECORDS",
            "uncertainty": "The customer's story was not weighed"}


def save_signs(run_uid: str, case_id: str, receiver: Receiver, at: str) -> None:
    signs = {"account_id": receiver.account_id, "score": receiver.score, "signs": receiver.signs}
    store.add_evidence(run_uid, case_id, f"SIGNS-{receiver.account_id}", "SIGNS", json.dumps(signs, ensure_ascii=False), at)


def signs_of(run_uid: str, case_id: str) -> List[Dict[str, Any]]:
    found = [json.loads(e["text"]) for e in store.evidence_of(run_uid, case_id, "SIGNS")]
    return [{**s, "level": "STRONG" if s["score"] >= STRONG else "SOME" if s["score"] >= SOME else "NONE"} for s in found]


def saved_verdict(run_uid: str, case_id: str, account_id: str) -> Optional[Dict[str, Any]]:
    row = store.one(
        "SELECT text FROM case_evidence WHERE run_uid = ? AND case_id = ? AND evidence_id = ? AND kind = 'VERDICT'",
        run_uid, case_id, f"VERDICT-{account_id}",
    )
    return json.loads(row["text"]) if row else None


def save_verdict(run_uid: str, case_id: str, account_id: str, verdict: Dict[str, Any], at: str) -> None:
    store.add_evidence(run_uid, case_id, f"VERDICT-{account_id}", "VERDICT", json.dumps(verdict, ensure_ascii=False), at)
