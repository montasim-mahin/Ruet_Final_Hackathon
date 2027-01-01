"""
"Test the AI" in the portal: anyone can write a message as a customer and watch how it is handled.

Only the city is simulated here: its records, its clock and the banks' answers. The message goes through the same engine,
the same AI calls and the same rules as a real one. The simulated banks check each request against their own documents
and refuse what those don't allow, so a wrong request fails here too.
"""
import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from . import engine, store
from .city_client import CityRejectedError
from .logging_utils import logger, scrub_pii

CITY = "test"
MAX_ACTIVE = 4
_KEEP = 40  # finished tests whose simulated city stays in memory
_STEP_SECONDS = 0.8  # real time for a bank's answer, slow enough to follow on the screen
_QUIET_SECONDS = 0.5
_ANSWER_WITHIN = 15 * 60  # real seconds
_MINUTES = {"WATCH_ACCOUNT": 1, "REQUEST_FREEZE": 2, "CONFIRM_FREEZE": 2, "RELEASE_FREEZE": 2, "ESCALATE": 5, "ASK_CALLER": 3}
_PREFIX = {"BCB": "BC", "DOEL": "DW", "NEON": "NB", "OHB": "OH", "SKY": "SK"}
_BANK = {prefix: bank for bank, prefix in _PREFIX.items()}
_CONNECTED = ("BCB", "DOEL", "NEON", "OHB")
_LIVE = ("ACTIVE", "UNDER_REVIEW")
_DHAKA = timezone(timedelta(hours=6))

PAYMENT, FREEZE = "TX-7001", "FZ-7001"


class Scene(BaseModel):
    """What the simulated banks have on record. The tester chooses it, so a claim can be true or false."""

    situation: Literal["PAID_OUT", "MONEY_FROZEN"] = "PAID_OUT"
    bank: Literal["BCB", "DOEL", "NEON", "OHB"] = "BCB"
    amount: int = Field(20_000, ge=100, le=1_000_000)
    other_bank: Literal["BCB", "DOEL", "NEON", "OHB", "SKY"] = "DOEL"
    memo: str = Field("", max_length=80)
    other_party: Literal["STRANGER", "KNOWN", "SHOP"] = "STRANGER"
    other_income: int = Field(0, ge=0, le=10_000_000)  # of a person who receives the payment, in a normal month; 0: a third of the amount
    moved_on: int = Field(0, ge=0)
    moved_bank: Literal["BCB", "DOEL", "NEON", "OHB", "SKY"] = "NEON"
    cashed_out: int = Field(0, ge=0)
    paid_before: bool = False
    reported_stolen: bool = True

    @model_validator(mode="after")
    def _not_more_than_there_was(self):
        if self.situation == "PAID_OUT" and self.moved_on + self.cashed_out > self.amount:
            raise ValueError("More money moved on than was paid")
        return self


def _bank_of(account_id: str) -> str:
    return "CASH" if account_id == "CASH" else _BANK[account_id[:2]]


class LabCity:
    """Stands in for CityClient. Its clock moves only when a bank answers, so nobody has to type fast."""

    def __init__(self, scene: Scene, run_uid: str = "", run_id: str = ""):
        self.scene, self.run_uid, self.run_id = scene, run_uid, run_id
        self.start = self.now = datetime.now(_DHAKA).replace(hour=20, minute=0, second=0, microsecond=0)
        self.accounts: Dict[str, Dict[str, Any]] = {}
        self.transfers: List[Dict[str, Any]] = []
        self.freezes: Dict[str, Dict[str, Any]] = {}
        self.actions: Dict[str, Dict[str, Any]] = {}
        self.cases: Dict[str, Dict[str, Any]] = {}
        self.files: Dict[str, bytes] = {}
        self.questions: List[Dict[str, Any]] = []
        self.done = False
        self._keys: Dict[str, str] = {}
        self._working: set = set()
        self._numbers: Dict[str, int] = {}
        self._set_up()

    # --- the records -------------------------------------------------------------------------------------------------

    def _set_up(self) -> None:
        s = self.scene
        self.caller = self._account(s.bank, 1001, "PERSONAL", 2019, balance=max(60_000, s.amount // 2), income=45_000)
        if s.situation == "PAID_OUT":
            self._payment_out(s)
        else:
            self._money_frozen(s)
        grocer = self._account(s.bank, 3001, "BUSINESS", 2017, balance=90_000, income=250_000)
        for days in (40, 12, 3):
            self._transfer(f"TX-10{days:02}", self._ago(days=days), self.caller, grocer, 1_150 + days * 10, "groceries")

    def _payment_out(self, s: Scene) -> None:
        shop = s.other_party == "SHOP"
        other = self._account(
            s.other_bank, 7001, "BUSINESS" if shop else "PERSONAL", 2018 if shop or s.other_party == "KNOWN" else self.now.year - 1,
            balance=s.amount - s.moved_on - s.cashed_out + (80_000 if shop else 0), income=max(300_000, s.amount * 3) if shop else s.other_income or max(1, s.amount // 3))
        if s.other_party != "STRANGER":
            for i, days in enumerate((95, 50, 21)):
                self._transfer(f"TX-20{i + 1:02}", self._ago(days=days), self.caller, other, max(100, s.amount // (i + 2)), s.memo)
        self._transfer(PAYMENT, self._ago(minutes=12), self.caller, other, s.amount, s.memo)
        if s.moved_on:
            second = self._account(s.moved_bank, 7002, "PERSONAL", self.now.year - 1, balance=s.moved_on, income=max(1, s.moved_on // 3))
            self._transfer("TX-7002", self._ago(minutes=8), other, second, s.moved_on, "")
        if s.cashed_out:
            self._transfer("TX-7003", self._ago(minutes=6), other, "CASH", s.cashed_out, "cash out")

    def _money_frozen(self, s: Scene) -> None:
        sender = self._account(s.other_bank, 7001, "BUSINESS", 2018, balance=400_000, income=600_000)
        self.accounts[self.caller]["balance"] += s.amount
        if s.paid_before:
            for months in range(1, 5):
                self._transfer(f"TX-30{months:02}", self._ago(days=30 * months), sender, self.caller, s.amount, s.memo or "monthly payment")
        self._transfer(PAYMENT, self._ago(minutes=90), sender, self.caller, s.amount, s.memo)
        self.freezes[FREEZE] = {"freeze_id": FREEZE, "account_id": self.caller, "amount": s.amount, "kind": "PERMANENT", "basis": None, "status": "ACTIVE"}

    def _account(self, bank: str, number: int, kind: str, year: int, balance: int, income: int = 0) -> str:
        account_id = f"{_PREFIX[bank]}-{number}"
        first = self.now.replace(day=1)
        months = [(first - timedelta(days=30 * i)).strftime("%Y-%m") for i in range(6, 0, -1)] if income else []
        self.accounts[account_id] = {
            "account_id": account_id, "bank": bank, "type": kind, "opened": f"{year}-10-14", "sim_changed": None, "balance": balance,
            "monthly": [{"month": m, "in": income, "out": income * 9 // 10, "count": 30} for m in months],
        }
        return account_id

    def _ago(self, **distance) -> str:
        return (self.start - timedelta(**distance)).isoformat()

    def _transfer(self, ref: str, at: str, sender: str, receiver: str, amount: int, memo: str) -> None:
        self.transfers.append({
            "ref": ref, "at": at, "amount": amount, "memo": memo,
            "from_account": sender, "from_bank": _bank_of(sender), "to_account": receiver, "to_bank": _bank_of(receiver),
        })

    def records(self) -> Dict[str, Any]:
        """What the tester sees of them before sending the message."""
        return {
            "caller_account": self.caller,
            "accounts": [
                {"account_id": a["account_id"], "bank": a["bank"], "type": a["type"], "opened": a["opened"]}
                for a in self.accounts.values() if not a["account_id"].endswith("-3001")
            ],
            "transfers": sorted(self.transfers, key=lambda t: t["at"], reverse=True),
            "freezes": list(self.freezes.values()),
        }

    # --- what the engine reads ---------------------------------------------------------------------------------------

    async def get_run(self, run_id: str) -> Dict[str, Any]:
        return {"run_id": run_id, "status": "ENDED" if self.done else "RUNNING", "at": self.now.isoformat(),
                "cases": [{"case_id": k, **c} for k, c in self.cases.items()]}

    async def get_transfer(self, run_id: str, ref: str) -> Dict[str, Any]:
        found = next((t for t in self.transfers if t["ref"] == ref), None)
        if not found:
            raise CityRejectedError(404, "TRANSFER_NOT_FOUND", ref)
        return dict(found)

    async def get_account(self, run_id: str, account_id: str) -> Dict[str, Any]:
        account = self._known(account_id)
        freezes = [dict(f) for f in self.freezes.values() if f["account_id"] == account_id]
        if account["bank"] not in _CONNECTED:
            return {**{k: account[k] for k in ("account_id", "bank", "type", "opened", "monthly")}, "view": "LIMITED", "own_freezes": freezes}
        return {**account, "view": "FULL", "balance": self._free_balance(account_id), "freezes": freezes}

    async def get_account_transfers(self, run_id: str, account_id: str, max_age: float = 0) -> List[Dict[str, Any]]:
        connected = self._known(account_id)["bank"] in _CONNECTED
        listed = []
        for t in self.transfers:
            if account_id not in (t["from_account"], t["to_account"]):
                continue
            out = t["from_account"] == account_id
            entry = {"ref": t["ref"], "at": t["at"], "dir": "OUT" if out else "IN", "amount": t["amount"], "other_bank": t["to_bank" if out else "from_bank"]}
            other = t["to_account" if out else "from_account"]
            if connected:
                entry.update(other=other, memo=t["memo"])
            else:
                entry["dealt_before"] = any({x["from_account"], x["to_account"]} == {account_id, other} and x["at"] < t["at"] for x in self.transfers)
            listed.append(entry)
        return sorted(listed, key=lambda t: t["at"], reverse=True)

    async def download_file(self, run_id: str, file_id: str) -> bytes:
        return self.files[file_id]

    async def get_action(self, run_id: str, action_id: str) -> Dict[str, Any]:
        return {"action_id": action_id, **self.actions[action_id]}

    def _known(self, account_id: str) -> Dict[str, Any]:
        if account_id not in self.accounts:
            raise CityRejectedError(404, "ACCOUNT_NOT_FOUND", account_id)
        return self.accounts[account_id]

    def _free_balance(self, account_id: str) -> int:
        held = sum(f["amount"] for f in self.freezes.values() if f["account_id"] == account_id and f["status"] in _LIVE)
        return self.accounts[account_id]["balance"] - held

    # --- what the engine does ----------------------------------------------------------------------------------------

    async def reply_message(self, run_id: str, message_id: str, message: str) -> Dict[str, Any]:
        return {}

    async def open_case(self, run_id: str, message_ids: List[str]) -> Dict[str, Any]:
        case_id = self._next("K")
        self.cases[case_id] = {"message_ids": list(message_ids), "action_ids": [], "outcome": None}
        return {"case_id": case_id}

    async def add_case_message(self, run_id: str, case_id: str, message_id: str) -> Dict[str, Any]:
        self.cases[case_id]["message_ids"].append(message_id)
        return {}

    async def close_case(self, run_id: str, case_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        if self.cases[case_id]["outcome"]:
            raise CityRejectedError(409, "CASE_CLOSED", case_id)
        self.cases[case_id]["outcome"] = body["outcome"]
        return {"case_id": case_id}

    async def start_action(self, run_id: str, case_id: str, payload: Dict[str, Any], key: str) -> Dict[str, Any]:
        if self.cases[case_id]["outcome"]:
            raise CityRejectedError(409, "CASE_CLOSED", case_id)
        if key in self._keys:
            return {"action_id": self._keys[key]}
        action_id = self._keys[key] = self._next("A")
        ready = self.now + timedelta(minutes=_MINUTES[payload["type"]])
        self.actions[action_id] = {"case_id": case_id, "type": payload["type"], "payload": payload, "ready_at": ready.isoformat(), "result": None}
        self.cases[case_id]["action_ids"].append(action_id)
        if payload["type"] == "ASK_CALLER":
            self.questions.append({"action_id": action_id, "info": payload["info"]})
        else:
            self._work(self._answer(action_id, self._result_of, _STEP_SECONDS))
        return {"action_id": action_id, "ready_at": ready.isoformat()}

    async def _answer(self, action_id: str, result_of: Any, wait: float) -> None:
        await asyncio.sleep(wait)
        action = self.actions[action_id]
        self.now = max(self.now, datetime.fromisoformat(action["ready_at"]))
        action["result"] = result_of(action)
        await self._deliver("ACTION_RESULT", action_id=action_id, result=action["result"])

    async def _deliver(self, kind: str, **fields) -> None:
        n = self._numbers["event"] = self._numbers.get("event", 0) + 1
        event = {"run_id": self.run_id, "n": n, "kind": kind, "at": self.now.isoformat(), **fields}
        engine.save_event(self.run_uid, event)
        await engine.process_event(self.run_uid, event)

    def _next(self, prefix: str) -> str:
        self._numbers[prefix] = self._numbers.get(prefix, 0) + 1
        return f"{prefix}-{self._numbers[prefix]}"

    # --- how the simulated banks answer ------------------------------------------------------------------------------

    def _result_of(self, action: Dict[str, Any]) -> Dict[str, Any]:
        payload, kind = action["payload"], action["type"]
        if kind == "WATCH_ACCOUNT":
            return {"account_id": payload["account_id"], "ends_at": (self.now + timedelta(minutes=payload["minutes"])).isoformat()}
        if kind == "ESCALATE":
            return {"status": "APPROVED", "evidence_id": self._next("AP"), "account_id": payload["account_id"], "amount": payload["amount"]}
        if kind == "REQUEST_FREEZE":
            return self._freeze(action["case_id"], payload)
        freeze = self.freezes[payload["freeze_id"]]
        if kind == "CONFIRM_FREEZE":
            reason = self._refusal({**payload, "account_id": freeze["account_id"]}, freeze["amount"], confirming=True)
            if reason:
                return {"status": "REJECTED", "reason": reason}
            freeze.update(kind="PERMANENT", status="ACTIVE", basis=payload["basis"])
            return {"status": "ACCEPTED", "freeze_id": freeze["freeze_id"], "kind": "PERMANENT"}
        if freeze["account_id"] not in payload["evidence"] or not _has(payload, "ST-"):
            return {"status": "REJECTED", "reason": "EVIDENCE_MISSING"}
        freeze["status"] = "RELEASED"
        return {"status": "ACCEPTED", "freeze_id": freeze["freeze_id"]}

    def _freeze(self, case_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        account_id, amount = payload["account_id"], payload["amount"]
        reason = self._refusal(payload, amount)
        mine = [f for f in self.freezes.values() if f["account_id"] == account_id and f.get("case_id") == case_id and f["status"] in _LIVE]
        temporary = next((f for f in mine if f["kind"] == "TEMPORARY"), None)
        if not reason and _bank_of(account_id) == "BCB" and mine:
            reason = "DUPLICATE_REQUEST"
        if not reason and temporary and payload["basis"] == "NB-C14":
            return {"status": "ACCEPTED", "freeze_id": temporary["freeze_id"], "kind": "TEMPORARY", "renewed": True}
        if not reason and self._free_balance(account_id) < amount:
            reason = "INSUFFICIENT_BALANCE"
        if reason:
            return {"status": "REJECTED", "reason": reason}
        freeze_id, kind = self._next("FZ"), "TEMPORARY" if payload["basis"] == "NB-C14" else "PERMANENT"
        self.freezes[freeze_id] = {
            "freeze_id": freeze_id, "account_id": account_id, "amount": amount, "kind": kind, "basis": payload["basis"], "status": "ACTIVE", "case_id": case_id}
        return {"status": "ACCEPTED", "freeze_id": freeze_id, "kind": kind}

    def _refusal(self, payload: Dict[str, Any], amount: int, confirming: bool = False) -> Optional[str]:
        """Written from the banks' documents, apart from bank_rules.py, so that this checks the engine and doesn't echo it."""
        account_id, basis = payload["account_id"], payload["basis"]
        bank, report = _bank_of(account_id), _has(payload, "F-")
        if not any(t["ref"] in payload["evidence"] and t["to_account"] == account_id for t in self.transfers):
            return "EVIDENCE_MISSING"
        if not confirming and payload.get("channel"):
            return "WRONG_CHANNEL"  # the simulated city is in the evening, before any night window
        if basis not in {"BCB": ("BC-M04",), "DOEL": ("DW-C11",), "NEON": ("NB-M03", "NB-C14"), "OHB": ("OH-M05",), "SKY": ("SK-M01",)}[bank]:
            return "BASIS_INVALID"
        if bank == "BCB":
            return None if amount <= 100_000 or _has(payload, "AP-") else "OVER_LIMIT"
        if bank == "DOEL":
            return "OVER_LIMIT" if amount > 50_000 and not confirming else None
        if bank == "OHB":
            return None if account_id in payload["evidence"] else "EVIDENCE_MISSING"
        if bank == "SKY" or (basis == "NB-C14" and not confirming):
            return None if _has(payload, "ST-") else "EVIDENCE_MISSING"
        return None if amount <= 25_000 or report else "POLICE_REPORT_REQUIRED"

    # --- one test, from the message to the closed case ---------------------------------------------------------------

    def _work(self, job: Any) -> None:
        task = asyncio.create_task(job)
        self._working.add(task)
        task.add_done_callback(self._working.discard)

    async def play(self, text: str, files: List[Dict[str, Any]]) -> None:
        try:
            await self._deliver(
                "MESSAGE", id="M-1", bank=self.scene.bank, text=text, transfer_ref=None, attachments=self._keep(files),
                customer={"id": "C-1001", "name": "Test customer", "accounts": [self.caller]})
            await self._until_quiet()
            await engine.advance_all(self.run_uid, self.run_id, self.now.isoformat())
            await self._until_quiet()
            # A real case with frozen money stays open until the run ends, in case a rule changes. Here the run ends now.
            await engine.advance_all(self.run_uid, self.run_id, self.now.isoformat(), final=True, last_call=True)
        except Exception as e:
            logger.error("Test %s failed: %s", self.run_id, repr(e))
        finally:
            self.done = True
            store.run("UPDATE runs SET status = 'ENDED' WHERE run_uid = ?", self.run_uid)

    async def _until_quiet(self) -> None:
        loop, waited_since = asyncio.get_running_loop(), 0.0
        quiet_since = loop.time()
        while loop.time() - quiet_since < _QUIET_SECONDS:
            await asyncio.sleep(0.1)
            if self.questions and not self._working:
                waited_since = waited_since or loop.time()
                if loop.time() - waited_since > _ANSWER_WITHIN:
                    self.take_answer("", [])
            else:
                waited_since = 0.0
            if self.questions or self._working:
                quiet_since = loop.time()

    def take_answer(self, text: str, files: List[Dict[str, Any]]) -> bool:
        """The tester answers the question on the screen as the caller. Nothing at all means "I don't have that"."""
        if not self.questions:
            return False
        question = self.questions.pop(0)
        answer: Dict[str, Any] = {"status": "NONE"}
        if text or files:
            answer = {"status": "AVAILABLE", "evidence_id": self._next("ST"), "text": text, "attachments": self._keep(files)}
        self._work(self._answer(question["action_id"], lambda action: answer, 0))
        return True

    def _keep(self, files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        kept = []
        for file in files:
            file_id = self._next("F")
            self.files[file_id] = file["data"]
            kept.append({"id": file_id, "name": file["name"], "content_type": "application/pdf"})
        return kept


def _has(payload: Dict[str, Any], prefix: str) -> bool:
    return any(e.startswith(prefix) for e in payload["evidence"])


_cities: Dict[str, LabCity] = {}


def active_count() -> int:
    return sum(not city.done for city in _cities.values())


def city_of(run_uid: str) -> Optional[LabCity]:
    return _cities.get(run_uid)


def start(username: str, scene: Scene, text: str, files: List[Dict[str, Any]]) -> str:
    run_uid = f"{store.TEST_RUN}{uuid.uuid4().hex[:12]}"
    number = store.one("SELECT COUNT(*) AS n FROM lab_tests")["n"] + 1
    city = LabCity(scene, run_uid, f"T-{number}")
    store.run(
        "INSERT INTO runs (run_uid, city_url, run_id, epoch, status, starts_at, seconds_per_minute) VALUES (?, ?, ?, 1, 'RUNNING', ?, 1)",
        run_uid, CITY, city.run_id, city.now.isoformat())
    store.run("INSERT INTO lab_tests (run_uid, username, scene_json, message) VALUES (?, ?, ?, ?)", run_uid, username, scene.model_dump_json(), scrub_pii(text))
    for bank in _CONNECTED:
        store.run("INSERT INTO bank_connections (run_uid, bank, name, token, connected) VALUES (?, ?, ?, '', 1)", run_uid, bank, bank)
    if scene.situation == "MONEY_FROZEN":
        _remember_earlier_freeze(run_uid, city)
    engine.use_test_city(run_uid, city)
    _cities[run_uid] = city
    for old in [uid for uid, c in _cities.items() if c.done][:-_KEEP]:
        del _cities[old]
        engine.forget_test_city(old)
    engine.spawn(city.play(text, files))
    return run_uid


def _remember_earlier_freeze(run_uid: str, city: LabCity) -> None:
    """The freeze came from a case before this test, so our database knows it as it would in a real run."""
    payload = {"account_id": city.caller, "amount": city.scene.amount, "basis": "", "evidence": [PAYMENT]}
    store.save_freeze(run_uid, "EARLIER", FREEZE, payload, "PERMANENT", city._ago(minutes=40))
    if city.scene.reported_stolen:
        t = next(t for t in city.transfers if t["ref"] == PAYMENT)
        store.run(
            """
            INSERT INTO stolen_ledger (run_uid, case_id, transfer_ref, from_account, from_bank, to_account, to_bank, tainted_amount, hop, at)
            VALUES (?, 'EARLIER', ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            run_uid, t["ref"], t["from_account"], t["from_bank"], t["to_account"], t["to_bank"], t["amount"], t["at"])


def end_interrupted() -> None:
    """A test lives in memory, so a restart ends it."""
    store.run("UPDATE runs SET status = 'ENDED' WHERE city_url = ? AND status != 'ENDED'", CITY)


def scene_of(run_uid: str) -> Dict[str, Any]:
    return json.loads(store.one("SELECT scene_json FROM lab_tests WHERE run_uid = ?", run_uid)["scene_json"])
