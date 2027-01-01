import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import assess, store
from .auth import create_token, get_current_user, require_admin
from .city_client import CityRejectedError, CityUnavailableError, CityUncertainError
from .db import tx
from .engine import city_client
from .login_guard import LoginGuard
from .passwords import hash_password, password_matches

router = APIRouter(prefix="/api", tags=["portal"])


class LoginReq(BaseModel):
    username: str
    password: str


class SignupReq(BaseModel):
    username: str = Field(min_length=3, max_length=40, pattern=r"^[\w.-]+$")
    password: str = Field(min_length=8, max_length=200)
    bank: str


class NoticeReq(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=4000)


class CorrectionReq(BaseModel):
    wrong_decision: str = Field(min_length=1, max_length=500)
    correction_note: str = Field(min_length=1, max_length=1000)


_guard = LoginGuard()


@router.post("/auth/login")
def login(req: LoginReq, request: Request):
    who = (req.username.lower(), request.client.host if request.client else "")
    wait = _guard.seconds_to_wait(who)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many wrong passwords. Try again in {-(-wait // 60)} minutes.", headers={"Retry-After": str(wait)})
    with tx() as c:
        user = c.execute("SELECT * FROM portal_users WHERE username = ?", (req.username,)).fetchone()
    if not user or not password_matches(req.password, user["password_hash"]):
        _guard.failed(who)
        raise HTTPException(status_code=401, detail="Wrong username or password")
    _guard.succeeded(who)
    if user["status"] != "APPROVED":
        raise HTTPException(status_code=403, detail=f"Account is {user['status']}. Wait for admin approval.")
    tok = create_token({"username": user["username"], "role": user["role"], "bank": user["bank"]})
    return {"token": tok, "user": {"username": user["username"], "role": user["role"], "bank": user["bank"], "status": user["status"]}}


@router.post("/auth/signup")
def signup(req: SignupReq):
    if req.bank not in ("BCB", "DOEL", "NEON", "OHB", "SKY"):
        raise HTTPException(status_code=400, detail="Invalid bank id")
    with tx() as c:
        exists = c.execute("SELECT 1 FROM portal_users WHERE username = ?", (req.username,)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="Username already exists")
        c.execute(
            "INSERT INTO portal_users (username, password_hash, role, bank, status) VALUES (?, ?, 'BANK', ?, 'PENDING')",
            (req.username, hash_password(req.password), req.bank),
        )
    return {"status": "PENDING", "message": "Account created. Waiting for admin approval."}


@router.get("/admin/overview")
def admin_overview(user: Dict[str, Any] = Depends(require_admin)):
    cost = store.one(
        "SELECT COALESCE(SUM(cost_usd), 0) AS usd, COALESCE(SUM(prompt_tokens + candidates_tokens + thoughts_tokens), 0) AS tokens, COUNT(*) AS calls FROM llm_usage")
    return {
        "banks": store.rows("SELECT username, bank, status, created_at FROM portal_users WHERE role = 'BANK' ORDER BY status = 'PENDING' DESC, created_at"),
        "runs": store.rows(
            """
            SELECT r.run_uid, r.run_id, r.status, r.created_at,
                (SELECT COUNT(*) FROM cases c WHERE c.run_uid = r.run_uid) AS cases,
                (SELECT COUNT(*) FROM cases c WHERE c.run_uid = r.run_uid AND c.status = 'OPEN') AS open_cases,
                (SELECT COALESCE(SUM(u.cost_usd), 0) FROM llm_usage u WHERE u.run_uid = r.run_uid) AS cost_usd
            FROM runs r WHERE NOT is_test(r.run_uid) ORDER BY r.rowid DESC LIMIT 12
            """),
        "activity": store.rows(
            """
            SELECT s.id, s.run_uid, r.run_id, s.case_id, s.at, s.step_type, s.summary, c.caller_bank FROM case_steps s
            JOIN runs r USING (run_uid) LEFT JOIN cases c ON c.run_uid = s.run_uid AND c.case_id = s.case_id
            WHERE NOT is_test(s.run_uid) ORDER BY s.id DESC LIMIT 25
            """),
        "failures": [*_failed_actions(), *_failed_events()],
        "total_llm_cost_usd": cost["usd"],
        "total_tokens": cost["tokens"],
        "llm_calls": cost["calls"],
    }


def _failed_actions() -> List[Dict[str, Any]]:
    found = store.rows(
        """
        SELECT a.run_uid, r.run_id, a.case_id, a.action_type AS what, a.account_id, a.amount, a.status, a.result_json, a.updated_at AS at
        FROM actions a JOIN runs r USING (run_uid)
        WHERE NOT is_test(a.run_uid) AND a.status IN ('FAILED', 'REJECTED', 'REFUSED', 'UNKNOWN', 'UNAVAILABLE') ORDER BY a.updated_at DESC LIMIT 30
        """)
    for action in found:
        result = json.loads(action.pop("result_json") or "{}")
        action["reason"] = result.get("reason") or result.get("error") or ""
    return found


def _failed_events() -> List[Dict[str, Any]]:
    return store.rows(
        """
        SELECT e.run_uid, r.run_id, NULL AS case_id, e.kind AS what, NULL AS account_id, 0 AS amount, 'FAILED' AS status,
            'Event ' || e.n || ' could not be processed' AS reason, e.created_at AS at
        FROM events e JOIN runs r USING (run_uid) WHERE e.processed = 2 AND NOT is_test(e.run_uid) ORDER BY e.id DESC LIMIT 10
        """)


@router.post("/admin/banks/{username}/approve")
def approve_bank(username: str, user: Dict[str, Any] = Depends(require_admin)):
    with tx() as c:
        c.execute("UPDATE portal_users SET status = 'APPROVED' WHERE username = ? AND role = 'BANK'", (username,))
    return {"status": "APPROVED"}


@router.post("/admin/banks/{username}/suspend")
def suspend_bank(username: str, user: Dict[str, Any] = Depends(require_admin)):
    with tx() as c:
        c.execute("UPDATE portal_users SET status = 'SUSPENDED' WHERE username = ? AND role = 'BANK'", (username,))
    return {"status": "SUSPENDED"}


# --- cases ----------------------------------------------------------------------------------------------------------
#
# A case can cross banks. The caller's own bank sees all of it. Another bank in the trail needs the money's path, the
# freezes and the reasons, to review what was done to its accounts. It doesn't need the caller's identity, words or files.

_HIDDEN = "Only the caller's bank can see this"
_CALLER_STEPS = {"CASE_OPENED", "CALLER_UPDATE", "PDF_ANALYZED", "RESULT_ASK_CALLER"}
_CALLER_FIELDS = ("caller_customer_id", "message_to_caller")


def _view_of(user: Dict[str, Any], case: Dict[str, Any]) -> str:
    """FULL, PARTNER, or "" when the case doesn't concern this user's bank. A test belongs to whoever started it."""
    if store.is_test(case["run_uid"]):
        return "FULL" if store.may_see_test(user, case["run_uid"]) else ""
    if user["role"] == "ADMIN" or user["bank"] == case["caller_bank"]:
        return "FULL"
    return "PARTNER" if user["bank"] in json.loads(case["involved_banks_json"] or "[]") else ""


def _shown(case: Dict[str, Any], view: str) -> Dict[str, Any]:
    case["view"] = view
    case["involved_banks"] = json.loads(case.pop("involved_banks_json") or "[]")
    accounts = json.loads(case.pop("caller_accounts_json", None) or "[]")
    case["caller_accounts"] = accounts if view == "FULL" else []
    if view == "PARTNER":
        case.update({field: _HIDDEN for field in _CALLER_FIELDS})
    case["urgent"] = case["status"] == "OPEN" and case["traced_stolen_amount"] > case["frozen_amount"]
    return case


def _case_for(user: Dict[str, Any], run_uid: str, case_id: str) -> Dict[str, Any]:
    case = store.one("SELECT c.*, r.run_id, r.status AS run_status FROM cases c JOIN runs r USING (run_uid) WHERE c.run_uid = ? AND c.case_id = ?", run_uid, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    view = _view_of(user, case)
    if not view:
        raise HTTPException(status_code=403, detail="This case doesn't involve your bank")
    return _shown(case, view)


@router.get("/portal/cases")
def list_cases(user: Dict[str, Any] = Depends(get_current_user)):
    found = store.rows("SELECT c.*, r.run_id, r.status AS run_status FROM cases c JOIN runs r USING (run_uid) WHERE NOT is_test(run_uid) ORDER BY r.rowid DESC, c.rowid DESC LIMIT 400")
    return {"cases": [_shown(c, view) for c in found if (view := _view_of(user, c))]}


@router.get("/portal/cases/{run_uid:path}/{case_id}")
def get_case_detail(run_uid: str, case_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    return case_record(_case_for(user, run_uid, case_id), user)


def case_record(case: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    """Everything the case page shows, cut down to what this user may see."""
    if "view" not in case:
        case = _shown(case, _view_of(user, case))
    run_uid, case_id, full = case["run_uid"], case["case_id"], case["view"] == "FULL"
    steps = store.rows("SELECT * FROM case_steps WHERE run_uid = ? AND case_id = ? ORDER BY id", run_uid, case_id)
    for step in steps:
        step["evidence"] = json.loads(step.pop("evidence_json") or "[]")
        step["result"] = json.loads(step.pop("result_json") or "{}") if full else {}
        if not full and step["step_type"] in _CALLER_STEPS:
            step["summary"], step["uncertainty"] = _HIDDEN, ""
    return {
        "case": case,
        "messages": store.rows(
            "SELECT message_id, bank, text_summary, understood_json, at FROM case_messages WHERE run_uid = ? AND case_id = ? ORDER BY at", run_uid, case_id) if full else [],
        "ai_calls": store.one("SELECT COUNT(*) AS n FROM llm_usage WHERE run_uid = ? AND case_id = ?", run_uid, case_id)["n"],
        "steps": steps,
        "freezes": store.freezes_of(run_uid, case_id),
        "ledger": store.rows("SELECT * FROM stolen_ledger WHERE run_uid = ? AND case_id = ? ORDER BY hop, id", run_uid, case_id),
        "honest_accounts": [e["evidence_id"].removeprefix("VERDICT-") for e in store.evidence_of(run_uid, case_id, "VERDICT")
                            if json.loads(e["text"]).get("receiver_is_honest")],
        "signs": assess.signs_of(run_uid, case_id),
        "linked_cases": _linked_cases(run_uid, case_id, user),
        "corrections": [c for c in store.rows("SELECT * FROM officer_corrections WHERE run_uid = ? AND case_id = ? ORDER BY id", run_uid, case_id)
                        if user["role"] == "ADMIN" or c["bank"] in (user["bank"], "ADMIN")],
    }


def _linked_cases(run_uid: str, case_id: str, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Other victims whose money reached the same account, unless we judged that account honest."""
    found = store.rows(
        """
        SELECT other.run_uid, other.case_id, other.criminal_account_id, other.amount, c.caller_bank, c.involved_banks_json, c.outcome, c.status
        FROM linked_cases mine
        JOIN linked_cases other ON other.run_uid = mine.run_uid AND other.criminal_account_id = mine.criminal_account_id AND other.case_id != mine.case_id
        JOIN cases c ON c.run_uid = other.run_uid AND c.case_id = other.case_id
        WHERE mine.run_uid = ? AND mine.case_id = ? AND NOT EXISTS (
            SELECT 1 FROM case_evidence e WHERE e.run_uid = mine.run_uid AND e.case_id IN (mine.case_id, other.case_id)
            AND e.evidence_id = 'VERDICT-' || mine.criminal_account_id AND e.text LIKE '%"receiver_is_honest": true%')
        ORDER BY other.criminal_account_id, other.case_id
        """,
        run_uid, case_id,
    )
    for link in found:
        link["can_open"] = bool(_view_of(user, link))
        del link["involved_banks_json"]
    return found


@router.post("/portal/cases/{run_uid:path}/{case_id}/correction")
def add_correction(run_uid: str, case_id: str, req: CorrectionReq, user: Dict[str, Any] = Depends(get_current_user)):
    _case_for(user, run_uid, case_id)
    store.run(
        "INSERT INTO officer_corrections (bank, run_uid, case_id, officer_user, wrong_decision, correction_note) VALUES (?, ?, ?, ?, ?, ?)",
        user["bank"] or "ADMIN", run_uid, case_id, user["username"], req.wrong_decision, req.correction_note,
    )
    return {"status": "SAVED"}


@router.get("/portal/freezes")
def list_freezes(user: Dict[str, Any] = Depends(get_current_user)):
    """A bank sees the freezes on its own accounts."""
    found = store.rows("SELECT f.*, r.run_id FROM freezes f JOIN runs r USING (run_uid) WHERE NOT is_test(run_uid) ORDER BY r.rowid DESC, f.created_at DESC LIMIT 400")
    return {"freezes": [f for f in found if user["role"] == "ADMIN" or f["bank"] == user["bank"]]}


@router.get("/portal/answers")
def list_answers(user: Dict[str, Any] = Depends(get_current_user)):
    """Messages that needed no case, with the reply we sent."""
    found = store.rows(
        """
        SELECT m.message_id, r.run_id, m.bank, m.intent, m.text_summary, m.reply_text, m.at FROM case_messages m JOIN runs r USING (run_uid)
        WHERE m.case_id IS NULL AND m.reply_text != '' AND NOT is_test(run_uid) ORDER BY r.rowid DESC, m.at DESC LIMIT 200
        """)
    return {"answers": [m for m in found if user["role"] == "ADMIN" or m["bank"] == user["bank"]]}


# --- notices and documents ------------------------------------------------------------------------------------------

@router.get("/portal/notices")
def list_notices(user: Dict[str, Any] = Depends(get_current_user)):
    with tx() as c:
        if user["role"] == "ADMIN":
            rows = [dict(r) for r in c.execute("SELECT * FROM bank_notices ORDER BY id DESC").fetchall()]
        else:
            rows = [dict(r) for r in c.execute("SELECT * FROM bank_notices WHERE bank = ? ORDER BY id DESC", (user["bank"],)).fetchall()]
    return {"notices": rows}


@router.post("/portal/notices")
def create_notice(req: NoticeReq, user: Dict[str, Any] = Depends(get_current_user)):
    bank = user["bank"] or "CITY"
    with tx() as c:
        cur = c.execute("INSERT INTO bank_notices (bank, title, content) VALUES (?, ?, ?)", (bank, req.title, req.content))
        nid = cur.lastrowid
    return {"id": nid, "bank": bank, "title": req.title, "content": req.content}


@router.put("/portal/notices/{notice_id}")
def update_notice(notice_id: int, req: NoticeReq, user: Dict[str, Any] = Depends(get_current_user)):
    with tx() as c:
        row = c.execute("SELECT bank FROM bank_notices WHERE id = ?", (notice_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Notice not found")
        if user["role"] != "ADMIN" and row["bank"] != user["bank"]:
            raise HTTPException(status_code=403, detail="Forbidden")
        c.execute("UPDATE bank_notices SET title = ?, content = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (req.title, req.content, notice_id))
    return {"status": "UPDATED"}


@router.delete("/portal/notices/{notice_id}")
def delete_notice(notice_id: int, user: Dict[str, Any] = Depends(get_current_user)):
    with tx() as c:
        row = c.execute("SELECT bank FROM bank_notices WHERE id = ?", (notice_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Notice not found")
        if user["role"] != "ADMIN" and row["bank"] != user["bank"]:
            raise HTTPException(status_code=403, detail="Forbidden")
        c.execute("DELETE FROM bank_notices WHERE id = ?", (notice_id,))
    return {"status": "DELETED"}


@router.get("/portal/documents")
def list_documents(user: Dict[str, Any] = Depends(get_current_user)):
    """The library of the latest run, read-only. Texts are fetched one by one."""
    found = store.rows(
        """
        SELECT doc_id, issuer, title, effective, replaces, withdrawn, body = '' AS is_pdf FROM run_documents
        WHERE run_uid = (SELECT d.run_uid FROM run_documents d JOIN runs r USING (run_uid) ORDER BY r.rowid DESC LIMIT 1)
        ORDER BY issuer, doc_id
        """)
    return {"documents": [d for d in found if _may_read(user, d["issuer"])]}


@router.get("/portal/documents/{doc_id}")
def read_document(doc_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    return _document_for(user, doc_id)


@router.get("/portal/documents/{doc_id}/file")
async def read_document_file(doc_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    _document_for(user, doc_id)
    try:
        return Response(await city_client().download_document(doc_id), media_type="application/pdf")
    except (CityRejectedError, CityUnavailableError, CityUncertainError) as e:
        raise HTTPException(status_code=502, detail="The city's library didn't answer. Try again soon.") from e


def _document_for(user: Dict[str, Any], doc_id: str) -> Dict[str, Any]:
    found = store.one(
        """
        SELECT d.doc_id, d.issuer, d.title, d.effective, d.replaces, d.withdrawn, d.body, d.body = '' AS is_pdf
        FROM run_documents d JOIN runs r USING (run_uid) WHERE d.doc_id = ? ORDER BY r.rowid DESC LIMIT 1
        """,
        doc_id)
    if not found or not _may_read(user, found["issuer"]):
        raise HTTPException(status_code=404, detail="Document not found")
    return found


def _may_read(user: Dict[str, Any], issuer: str) -> bool:
    return user["role"] == "ADMIN" or issuer in (user["bank"], "CITY")
