"""Follows stolen money from transfer to transfer, and keeps the ledger of how much of it reached each account."""
import json
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import combinations
from typing import Any, Dict, List, Optional

from . import store
from .bank_rules import bank_of
from .city_client import CityClient, CityRejectedError, CityUnavailableError, CityUncertainError
from .db import tx
from .logging_utils import logger

MAX_HOPS = 6
CASH = "CASH"
_LOOKBACK = timedelta(hours=24)
_AMOUNT_TOLERANCE = 0.05
_SAME_THEFT = timedelta(minutes=30)
_MAX_COMPANIONS = 8
_CITY_ERRORS = (CityRejectedError, CityUnavailableError, CityUncertainError)


@dataclass
class Target:
    """An account that still holds stolen money."""

    account_id: str
    bank: str
    amount: int
    tx_refs: List[str]


@dataclass
class Trace:
    hops: List[Dict[str, Any]] = field(default_factory=list)
    targets: List[Target] = field(default_factory=list)
    stolen: int = 0
    cashed_out: int = 0
    untraceable: int = 0  # left an account, but the bank doesn't show where to
    complete: bool = True  # False when a lookup failed, so the picture may be wrong

    @property
    def refs(self) -> List[str]:
        return [h["transfer_ref"] for h in self.hops]


async def ensure_account_check(
    city: CityClient, run_uid: str, run_id: str, account_id: str, refresh: bool = False
) -> Optional[Dict[str, Any]]:
    """Looks an account up once in a run. The lookup itself is the 'account check' that some banks ask for."""
    if not refresh:
        row = store.one("SELECT data_json FROM account_checks WHERE run_uid = ? AND account_id = ?", run_uid, account_id)
        if row:
            return json.loads(row["data_json"])
    try:
        acc = await city.get_account(run_id, account_id)
    except _CITY_ERRORS as e:
        logger.warning("Account lookup failed for %s: %s", account_id, type(e).__name__)
        return None
    store.run(
        "INSERT OR REPLACE INTO account_checks (run_uid, account_id, bank, view_type, data_json) VALUES (?, ?, ?, ?, ?)",
        run_uid, account_id, acc.get("bank", ""), acc.get("view", "LIMITED"), json.dumps(acc),
    )
    return acc


async def find_theft_transfers(city: CityClient, run_id: str, account_id: str, claimed: int, at: str) -> List[str]:
    """
    The caller gave no transfer id. Accept only what the records make clear: recent payments to people this account
    never paid before, whose amount is what the caller reported. Anything less certain is asked, not guessed.
    """
    if claimed <= 0:
        return []
    try:
        transfers = await city.get_account_transfers(run_id, account_id)
    except _CITY_ERRORS:
        return []
    strangers = _payments_to_strangers(transfers, datetime.fromisoformat(at))
    single = [tr["ref"] for tr in strangers if _is_about(tr["amount"], claimed)]
    if len(single) == 1:
        return single
    if not single and strangers and _is_about(sum(tr["amount"] for tr in strangers), claimed):
        return [tr["ref"] for tr in strangers]
    return []


async def find_companions(city: CityClient, run_id: str, ref: str, claimed: int, count: int) -> List[str]:
    """
    A thief often empties an account in several payments, but the caller names one. The others are added only when the
    caller's own words cover them: the total they reported, or the number of payments.
    """
    try:
        named = await city.get_transfer(run_id, ref)
        transfers = await city.get_account_transfers(run_id, named["from_account"])
    except _CITY_ERRORS:
        return []
    when = datetime.fromisoformat(named["at"])
    near = [tr for tr in _payments_to_strangers(transfers, when + _SAME_THEFT)
            if tr["ref"] != ref and abs(datetime.fromisoformat(tr["at"]) - when) <= _SAME_THEFT]
    near = sorted(near, key=lambda tr: -tr["amount"])[:_MAX_COMPANIONS]
    rest = claimed - named["amount"]
    if rest > claimed * _AMOUNT_TOLERANCE:
        groups = [g for size in range(1, len(near) + 1) for g in combinations(near, size)]
        off = {g_index: abs(sum(tr["amount"] for tr in g) - rest) for g_index, g in enumerate(groups)}
        best = min(off.values(), default=None)
        fitting = [groups[i] for i, distance in off.items() if distance == best and distance <= claimed * _AMOUNT_TOLERANCE]
        return [tr["ref"] for tr in fitting[0]] if len(fitting) == 1 else []
    if not claimed and count > 1:
        same_amount = [tr for tr in near if tr["amount"] == named["amount"]]
        for group in (same_amount, near):
            if len(group) == count - 1:
                return [tr["ref"] for tr in group]
    return []


def _is_about(amount: int, claimed: int) -> bool:
    return abs(amount - claimed) <= claimed * _AMOUNT_TOLERANCE


def _payments_to_strangers(transfers: List[Dict[str, Any]], now: datetime) -> List[Dict[str, Any]]:
    """The last day's payments to people this account never paid before."""
    recent, paid_before = [], set()
    for tr in transfers:
        if tr["dir"] != "OUT" or tr.get("other") in (None, CASH):
            continue
        age = now - datetime.fromisoformat(tr["at"])
        if timedelta(0) <= age <= _LOOKBACK:
            recent.append(tr)
        elif age > _LOOKBACK:
            paid_before.add(tr["other"])
    return [tr for tr in recent if tr["other"] not in paid_before]


async def trace_stolen_money(city: CityClient, run_uid: str, run_id: str, case_id: str, seeds: List[str]) -> Trace:
    """
    Breadth-first from the stolen transfers. An account passes on at most the stolen amount it received, and never what
    we have frozen there: a payment made after the freeze comes from the owner's other money.
    """
    freezes = [f for f in store.freezes_of(run_uid, case_id) if f["status"] in store.LIVE_FREEZES]
    trace = Trace()
    first: List[Dict[str, Any]] = []
    for ref in seeds:
        try:
            first.append(await city.get_transfer(run_id, ref))
        except CityRejectedError:
            continue  # the caller named a transfer that doesn't exist
        except _CITY_ERRORS:
            trace.complete = False
    visited = set()
    held: Dict[str, Dict[str, Any]] = {}
    outgoing: Dict[str, Optional[List[Dict[str, Any]]]] = {}

    for seed in sorted(first, key=lambda t: t["at"]):
        if seed["ref"] in visited:
            continue
        visited.add(seed["ref"])
        trace.stolen += seed["amount"]
        queue = deque([(seed, seed["amount"], 1)])
        while queue:
            transfer, stolen, hop = queue.popleft()
            account, bank = transfer["to_account"], transfer["to_bank"]
            trace.hops.append(
                {
                    "transfer_ref": transfer["ref"], "from_account": transfer["from_account"], "from_bank": transfer["from_bank"],
                    "to_account": account, "to_bank": bank, "tainted_amount": stolen, "hop": hop, "at": transfer["at"],
                }
            )
            if CASH in (account, bank):
                trace.cashed_out += stolen
                continue
            entry = held.setdefault(account, {"bank": bank or bank_of(account), "amount": 0, "refs": []})
            entry["amount"] += stolen
            entry["refs"].append(transfer["ref"])
            if hop >= MAX_HOPS:
                continue
            if account not in outgoing:
                outgoing[account] = await _outgoing(city, run_id, account)
            if outgoing[account] is None:
                trace.complete = False
                continue
            remaining = stolen
            for tr in outgoing[account]:
                if remaining <= 0:
                    break
                if tr["at"] < transfer["at"] or tr["ref"] in visited:
                    continue
                locked = sum(f["amount"] for f in freezes if f["account_id"] == account and f["locked_since"] <= tr["at"])
                moved = min(tr["amount"], remaining, max(0, entry["amount"] - locked))
                if not moved:
                    continue
                visited.add(tr["ref"])
                remaining -= moved
                entry["amount"] -= moved
                onward = await _full_transfer(city, run_id, account, entry["bank"], tr)
                if onward:
                    queue.append((onward, moved, hop + 1))
                else:
                    trace.untraceable += moved

    trace.targets = [Target(acc, e["bank"], e["amount"], e["refs"]) for acc, e in held.items() if e["amount"] > 0]
    if trace.complete:
        _save_ledger(run_uid, case_id, trace.hops)
    return trace


async def _outgoing(city: CityClient, run_id: str, account_id: str) -> Optional[List[Dict[str, Any]]]:
    try:
        transfers = await city.get_account_transfers(run_id, account_id)
    except _CITY_ERRORS as e:
        logger.warning("Transfers lookup failed for %s: %s", account_id, type(e).__name__)
        return None
    return sorted((t for t in transfers if t["dir"] == "OUT"), key=lambda t: t["at"])


async def _full_transfer(
    city: CityClient, run_id: str, account_id: str, bank: str, tr: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    receiver = tr.get("other") or (CASH if tr["other_bank"] == CASH else None)
    if receiver:
        return {
            "ref": tr["ref"], "at": tr["at"], "amount": tr["amount"],
            "from_account": account_id, "from_bank": bank, "to_account": receiver, "to_bank": tr["other_bank"],
        }
    try:  # a bank that isn't connected hides the receiver in its list; the transfer itself may show it
        full = await city.get_transfer(run_id, tr["ref"])
        return full if full.get("to_account") else None
    except _CITY_ERRORS:
        return None


def _save_ledger(run_uid: str, case_id: str, hops: List[Dict[str, Any]]) -> None:
    received: Dict[str, int] = {}
    with tx() as c:
        c.execute("DELETE FROM stolen_ledger WHERE run_uid = ? AND case_id = ?", (run_uid, case_id))
        for h in hops:
            c.execute(
                """
                INSERT OR REPLACE INTO stolen_ledger
                (run_uid, case_id, transfer_ref, from_account, from_bank, to_account, to_bank, tainted_amount, hop, at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_uid, case_id, h["transfer_ref"], h["from_account"], h["from_bank"],
                    h["to_account"], h["to_bank"], h["tainted_amount"], h["hop"], h["at"],
                ),
            )
            if CASH not in (h["to_account"], h["to_bank"]):
                received[h["to_account"]] = received.get(h["to_account"], 0) + h["tainted_amount"]
        for account_id, amount in received.items():  # lets the portal connect victims of the same account
            c.execute(
                "INSERT OR REPLACE INTO linked_cases (run_uid, criminal_account_id, case_id, amount) VALUES (?, ?, ?, ?)",
                (run_uid, account_id, case_id, amount),
            )
