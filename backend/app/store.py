"""Case records: everything the engine reads and writes about a run, in one place."""
import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from .bank_rules import BankPolicy, bank_of, default_policy
from .db import tx
from .logging_utils import scrub_pii

LIVE_FREEZES = ("ACTIVE", "UNDER_REVIEW")
OPEN_ACTIONS = ("INTENT", "PENDING", "UNKNOWN", "UNAVAILABLE")


TEST_RUN = "test::"  # how the run_uid of a test in the portal starts


def is_test(run_uid: str) -> bool:
    return run_uid.startswith(TEST_RUN)


def may_see_test(user: Dict[str, Any], run_uid: str) -> bool:
    test = one("SELECT username FROM lab_tests WHERE run_uid = ?", run_uid)
    return bool(test) and (user["role"] == "ADMIN" or test["username"] == user["username"])


def rows(sql: str, *params) -> List[Dict[str, Any]]:
    with tx() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def one(sql: str, *params) -> Optional[Dict[str, Any]]:
    found = rows(sql, *params)
    return found[0] if found else None


def run(sql: str, *params) -> None:
    with tx() as c:
        c.execute(sql, params)


def get_case(run_uid: str, case_id: str) -> Optional[Dict[str, Any]]:
    return one("SELECT * FROM cases WHERE run_uid = ? AND case_id = ?", run_uid, case_id)


def open_case_ids(run_uid: str) -> List[str]:
    return [r["case_id"] for r in rows("SELECT case_id FROM cases WHERE run_uid = ? AND status = 'OPEN'", run_uid)]


def update_case(run_uid: str, case_id: str, **fields) -> None:
    columns = ", ".join(f"{name} = ?" for name in fields)
    run(f"UPDATE cases SET {columns} WHERE run_uid = ? AND case_id = ?", *fields.values(), run_uid, case_id)


def mark_unsure(run_uid: str, case_id: str, reason: str, would_change: str) -> None:
    update_case(run_uid, case_id, confidence_label="UNSURE", uncertainty_reason=reason, what_would_change=would_change)


def record_step(
    run_uid: str,
    case_id: str,
    at: str,
    step_type: str,
    summary: str,
    evidence: Optional[List[str]] = None,
    basis_doc: str = "",
    result: Optional[Dict[str, Any]] = None,
    uncertainty: str = "",
) -> None:
    run(
        """
        INSERT INTO case_steps (run_uid, case_id, at, step_type, summary, evidence_json, basis_doc, result_json, uncertainty)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        run_uid,
        case_id,
        at,
        step_type,
        scrub_pii(summary),
        json.dumps(evidence or []),
        basis_doc,
        scrub_pii(json.dumps(result or {}, ensure_ascii=False)),
        scrub_pii(uncertainty),
    )


def add_involved_banks(run_uid: str, case_id: str, banks: List[str]) -> None:
    case = get_case(run_uid, case_id)
    known = json.loads(case["involved_banks_json"] or "[]")
    merged = known + [b for b in dict.fromkeys(banks) if b and b != "CASH" and b not in known]
    if merged != known:
        update_case(run_uid, case_id, involved_banks_json=json.dumps(merged))


# --- evidence -------------------------------------------------------------------------------------------------------

def add_evidence(run_uid: str, case_id: str, evidence_id: str, kind: str, text: str, at: str) -> None:
    run(
        "INSERT OR REPLACE INTO case_evidence (run_uid, case_id, evidence_id, kind, text, at) VALUES (?, ?, ?, ?, ?, ?)",
        run_uid, case_id, evidence_id, kind, scrub_pii(text or ""), at,
    )


def evidence_of(run_uid: str, case_id: str, kind: str) -> List[Dict[str, Any]]:
    return rows(
        "SELECT * FROM case_evidence WHERE run_uid = ? AND case_id = ? AND kind = ? ORDER BY at, evidence_id",
        run_uid, case_id, kind,
    )


def account_was_checked(run_uid: str, account_id: str) -> bool:
    return bool(one("SELECT 1 FROM account_checks WHERE run_uid = ? AND account_id = ?", run_uid, account_id))


# --- officer corrections --------------------------------------------------------------------------------------------

def corrections_for(bank: str, run_uid: str) -> List[Dict[str, Any]]:
    """
    The newest corrections by this bank's officers or the admin, with the case that each one was about.
    What someone wrote about a test never guides a real case.
    """
    return rows(
        """
        SELECT o.id, o.wrong_decision, o.correction_note, o.case_id, r.run_id, c.case_type, c.outcome, c.report_to_bank
        FROM officer_corrections o
        LEFT JOIN cases c ON c.run_uid = o.run_uid AND c.case_id = o.case_id
        LEFT JOIN runs r ON r.run_uid = o.run_uid
        WHERE o.bank IN (?, 'ADMIN') AND (? OR NOT is_test(o.run_uid)) ORDER BY o.id DESC LIMIT 8
        """,
        bank, is_test(run_uid),
    )


def corrections_used(run_uid: str, case_id: str) -> List[int]:
    steps = rows("SELECT result_json FROM case_steps WHERE run_uid = ? AND case_id = ? AND step_type = 'CORRECTION_USED'", run_uid, case_id)
    return [json.loads(s["result_json"])["correction_id"] for s in steps]


def record_corrections_used(run_uid: str, case_id: str, at: str, corrections: List[Dict[str, Any]], applied: Any) -> None:
    """Shows in the case which officer corrections the AI said it followed."""
    known = corrections_used(run_uid, case_id)
    for c in corrections:
        if c["id"] in (applied if isinstance(applied, list) else []) and c["id"] not in known:
            record_step(
                run_uid, case_id, at, "CORRECTION_USED",
                f"Followed an officer's correction from case {c['case_id']} (run {c['run_id']}): {c['correction_note']}",
                result={"correction_id": c["id"], "from_case": c["case_id"], "wrong_decision": c["wrong_decision"]},
            )


# --- actions and freezes --------------------------------------------------------------------------------------------

def actions_of(run_uid: str, case_id: str, action_type: Optional[str] = None) -> List[Dict[str, Any]]:
    found = rows("SELECT * FROM actions WHERE run_uid = ? AND case_id = ? ORDER BY rowid", run_uid, case_id)
    for action in found:
        action["payload"] = json.loads(action["payload_json"])
        action["result"] = json.loads(action["result_json"] or "{}")
    return [a for a in found if action_type in (None, a["action_type"])]


def freezes_of(run_uid: str, case_id: str) -> List[Dict[str, Any]]:
    return rows("SELECT * FROM freezes WHERE run_uid = ? AND case_id = ?", run_uid, case_id)


def refresh_frozen_amount(run_uid: str, case_id: str) -> None:
    total = sum(f["amount"] for f in freezes_of(run_uid, case_id) if f["status"] in LIVE_FREEZES)
    update_case(run_uid, case_id, frozen_amount=total)


def released_accounts(run_uid: str) -> set:
    """Accounts we found innocent in this run. They are not frozen again."""
    return {r["account_id"] for r in rows("SELECT account_id FROM freezes WHERE run_uid = ? AND status = 'RELEASED'", run_uid)}


# --- bank rules in this run -----------------------------------------------------------------------------------------

def get_policy(run_uid: str, bank: str) -> Optional[BankPolicy]:
    row = one("SELECT policy_json FROM bank_policies WHERE run_uid = ? AND bank = ?", run_uid, bank)
    return BankPolicy.from_dict(json.loads(row["policy_json"])) if row else default_policy(bank)


def save_policy(run_uid: str, policy: BankPolicy) -> None:
    run(
        "INSERT OR REPLACE INTO bank_policies (run_uid, bank, policy_json) VALUES (?, ?, ?)",
        run_uid, policy.bank, json.dumps(policy.to_dict()),
    )


def save_documents(run_uid: str, documents: List[Dict[str, Any]]) -> None:
    with tx() as c:
        for d in documents:
            c.execute(
                """
                INSERT OR REPLACE INTO run_documents (run_uid, doc_id, issuer, title, effective, replaces, body, withdrawn)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_uid, d["id"], d.get("issuer", ""), d.get("title", ""), d.get("effective", ""),
                    d.get("replaces"), d.get("body") or "", int(bool(d.get("withdrawn_at"))),
                ),
            )


def announcements(run_uid: str, bank: str) -> List[Dict[str, Any]]:
    """The bank's public notices from the library (N series), such as holiday hours. Manuals and circulars are for staff."""
    return rows(
        """
        SELECT title, effective, body FROM run_documents
        WHERE run_uid = ? AND issuer = ? AND doc_id LIKE '%-N%' AND withdrawn = 0 AND body != '' ORDER BY effective DESC
        """,
        run_uid, bank,
    )


def save_freeze(
    run_uid: str, case_id: str, freeze_id: str, payload: Dict[str, Any], kind: str, at: str, locked_since: Optional[str] = None
) -> None:
    """`created_at` is the last renewal. `locked_since` is when the money stopped being able to leave."""
    account_id = payload["account_id"]
    run(
        """
        INSERT OR REPLACE INTO freezes
        (run_uid, freeze_id, case_id, account_id, bank, amount, kind, status, basis_doc, evidence_json, created_at, locked_since)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?)
        """,
        run_uid, freeze_id, case_id, account_id, bank_of(account_id), payload["amount"], kind,
        payload["basis"], json.dumps(payload["evidence"]), at, locked_since or at,
    )


def mark_released(run_uid: str, case_id: str, freeze_id: str, account_id: str, at: str) -> None:
    """The freeze may come from another case of ours, or from an earlier shift that we never saw."""
    known = one("SELECT case_id FROM freezes WHERE run_uid = ? AND freeze_id = ?", run_uid, freeze_id)
    if not known:
        check = one("SELECT data_json FROM account_checks WHERE run_uid = ? AND account_id = ?", run_uid, account_id)
        listed = json.loads(check["data_json"]).get("freezes", []) if check else []
        amount = next((f["amount"] for f in listed if f["freeze_id"] == freeze_id), 0)
        save_freeze(run_uid, case_id, freeze_id, {"account_id": account_id, "amount": amount, "basis": "", "evidence": []}, "PERMANENT", at)
    run("UPDATE freezes SET status = 'RELEASED' WHERE run_uid = ? AND freeze_id = ?", run_uid, freeze_id)
    if known:
        refresh_frozen_amount(run_uid, known["case_id"])


def customers_of_case(run_uid: str, case_id: str) -> List[Dict[str, Any]]:
    """Everyone who wrote about this case, as the city described them in their messages."""
    wrote = {r["message_id"] for r in rows("SELECT message_id FROM case_messages WHERE run_uid = ? AND case_id = ?", run_uid, case_id)}
    events = (json.loads(e["payload_json"]) for e in rows("SELECT payload_json FROM events WHERE run_uid = ? AND kind = 'MESSAGE'", run_uid))
    return [e["customer"] for e in events if e["id"] in wrote]


def someone_else_wrote(run_uid: str, case_id: str) -> bool:
    """True when a writer doesn't own the account that the money left."""
    robbed = {r["from_account"] for r in rows("SELECT from_account FROM stolen_ledger WHERE run_uid = ? AND case_id = ? AND hop = 1", run_uid, case_id)}
    return bool(robbed) and any(not robbed & set(c.get("accounts", [])) for c in customers_of_case(run_uid, case_id))


def learn_freeze_duration(run_uid: str, freeze: Dict[str, Any], ended_at: str) -> None:
    """A temporary freeze ended earlier than its document says: plan renewals with the real time from now on."""
    policy = get_policy(run_uid, freeze["bank"])
    lasted = int((datetime.fromisoformat(ended_at) - datetime.fromisoformat(freeze["created_at"])).total_seconds() // 60)
    shorter = [r for r in policy.routes if r.temporary_minutes and 0 < lasted < r.temporary_minutes] if policy else []
    for route in shorter:
        route.temporary_minutes = lasted
    if shorter:
        save_policy(run_uid, policy)


def is_withdrawn(run_uid: str, doc_id: str) -> bool:
    return bool(one("SELECT 1 FROM run_documents WHERE run_uid = ? AND doc_id = ? AND withdrawn = 1", run_uid, doc_id))


def frozen_among(run_uid: str, account_ids: List[str]) -> List[str]:
    live = rows("SELECT DISTINCT account_id FROM freezes WHERE run_uid = ? AND status IN (?, ?)", run_uid, *LIVE_FREEZES)
    return [f["account_id"] for f in live if f["account_id"] in account_ids]
