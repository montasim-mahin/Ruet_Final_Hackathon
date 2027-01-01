"""Bank freeze rules as data, so a RULE_CHANGE event can replace them during a run."""
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

ACCOUNT_CHECK = "ACCOUNT_CHECK"
STATEMENT = "STATEMENT"
POLICE_REPORT = "POLICE_REPORT"
APPROVAL = "APPROVAL"
KNOWN_NEEDS = (ACCOUNT_CHECK, STATEMENT, POLICE_REPORT, APPROVAL)

BANK_BY_PREFIX = {"BC": "BCB", "DW": "DOEL", "NB": "NEON", "OH": "OHB", "SK": "SKY"}
MAX_TRACE_IDS = 5


def bank_of(account_id: Optional[str]) -> str:
    return BANK_BY_PREFIX.get((account_id or "")[:2], "")


@dataclass
class Route:
    """One way a bank document allows a freeze. Every route also needs a trace."""

    basis: str
    needs: List[str] = field(default_factory=list)
    max_amount: Optional[int] = None  # largest total this route covers
    per_request_max: Optional[int] = None  # larger totals are split into several requests
    temporary_minutes: Optional[int] = None  # None means the freeze is permanent
    confirm_report_above: Optional[int] = None  # confirming more than this needs a police report


@dataclass
class BankPolicy:
    bank: str
    routes: List[Route]
    single_request: bool = False  # the bank refuses a second request on one account in one case
    night_window: Optional[List[int]] = None  # [start, end] minutes of the day for channel NIGHT
    night_doc: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "BankPolicy":
        return BankPolicy(**{**data, "routes": [Route(**r) for r in data["routes"]]})


@dataclass
class Evidence:
    trace_ids: List[str]
    account_checked: bool = False
    statement_id: Optional[str] = None
    police_report_id: Optional[str] = None
    approval_id: Optional[str] = None
    approved_amount: int = 0


def default_policy(bank: str) -> Optional[BankPolicy]:
    """The rules in force before a run, read from the bank documents."""
    policies = {
        "BCB": BankPolicy("BCB", [Route("BC-M04", max_amount=100_000), Route("BC-M04", [APPROVAL])], single_request=True),
        "DOEL": BankPolicy("DOEL", [Route("DW-C11", per_request_max=50_000)]),
        "NEON": BankPolicy(
            "NEON",
            [
                Route("NB-M03", max_amount=25_000),
                Route("NB-M03", [POLICE_REPORT]),
                Route("NB-C14", [STATEMENT], temporary_minutes=30, confirm_report_above=25_000),
            ],
        ),
        "OHB": BankPolicy("OHB", [Route("OH-M05", [ACCOUNT_CHECK])], night_window=[23 * 60 + 30, 6 * 60], night_doc="OH-C07"),
        "SKY": BankPolicy("SKY", [Route("SK-M01", [STATEMENT])]),
    }
    return policies.get(bank)


def night_channel(policy: BankPolicy, city_time: str) -> Optional[str]:
    if not policy.night_window:
        return None
    hours, minutes = map(int, city_time.split("T")[1][:5].split(":"))
    now = hours * 60 + minutes
    start, end = policy.night_window
    inside = start <= now < end if start < end else (now >= start or now < end)
    return "NIGHT" if inside else None


def missing_for(route: Route, ev: Evidence) -> List[str]:
    have = {
        ACCOUNT_CHECK: ev.account_checked,
        STATEMENT: bool(ev.statement_id),
        POLICE_REPORT: bool(ev.police_report_id),
        APPROVAL: bool(ev.approval_id),
    }
    return [need for need in route.needs if not have[need]]


def evidence_ids(route: Route, ev: Evidence, account_id: str, extra_needs: Tuple[str, ...] = ()) -> List[str]:
    ids = list(ev.trace_ids[:MAX_TRACE_IDS])
    by_need = {
        ACCOUNT_CHECK: account_id,
        STATEMENT: ev.statement_id,
        POLICE_REPORT: ev.police_report_id,
        APPROVAL: ev.approval_id,
    }
    ids += [by_need[n] for n in (*route.needs, *extra_needs) if by_need[n]]
    return list(dict.fromkeys(ids))


def select_route(policy: BankPolicy, amount: int, ev: Evidence) -> Tuple[Optional[Route], List[str]]:
    """First route whose proof we have; otherwise everything that would open one."""
    fitting = [r for r in policy.routes if r.max_amount is None or amount <= r.max_amount]
    for route in fitting:
        if not missing_for(route, ev):
            return route, []
    return None, list(dict.fromkeys(need for r in fitting for need in missing_for(r, ev)))


def plan_freeze(
    policy: BankPolicy, account_id: str, amount: int, city_time: str, ev: Evidence
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Returns (REQUEST_FREEZE payloads, missing proof). Only ever the stolen amount."""
    if amount <= 0 or not ev.trace_ids:
        return [], []
    caps = [r.max_amount for r in policy.routes]
    if None not in caps:
        amount = min(amount, max(caps))
    route, missing = select_route(policy, amount, ev)
    if not route:
        return [], missing
    if APPROVAL in route.needs and ev.approved_amount:
        amount = min(amount, ev.approved_amount)

    step = route.per_request_max or amount
    chunks = [min(step, amount - done) for done in range(0, amount, step)]
    if policy.single_request:
        chunks = chunks[:1]
    channel = night_channel(policy, city_time)
    payloads = []
    for chunk in chunks:
        payload = {
            "type": "REQUEST_FREEZE",
            "account_id": account_id,
            "amount": chunk,
            "basis": route.basis,
            "evidence": evidence_ids(route, ev, account_id),
        }
        if channel:
            payload["channel"] = channel
        payloads.append(payload)
    return payloads, []


def _positive_int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _minutes(value: Any) -> Optional[int]:
    try:
        hours, minutes = map(int, str(value).split(":"))
        return hours * 60 + minutes if 0 <= hours < 24 and 0 <= minutes < 60 else None
    except ValueError:
        return None


def learn_missing_proof(policy: BankPolicy, basis: str, sent_evidence: List[str]) -> Optional[str]:
    """
    The bank refused our evidence under this document, so our reading of it was incomplete: believe the bank.
    Adds the most likely proof that we didn't send to the rule, and returns it.
    """
    sent = {
        STATEMENT: any(e.startswith("ST-") for e in sent_evidence),
        ACCOUNT_CHECK: any(e[:2] in BANK_BY_PREFIX for e in sent_evidence),
        POLICE_REPORT: any(e.startswith("F-") for e in sent_evidence),
    }
    routes = [r for r in policy.routes if r.basis == basis]
    need = next((n for n in sent if not sent[n]), None)
    if not routes or need is None or any(need in r.needs for r in routes):
        return None  # nothing left to try, or another refusal taught us this already
    for route in routes:
        route.needs.append(need)
    return need


def apply_rule_change(policy: BankPolicy, withdrawn: str, new_doc: str, extracted: Optional[Dict[str, Any]]) -> BankPolicy:
    """
    Builds the new policy. `extracted` is what the LLM read from the new document; every field is validated.
    Without it, the old requirements are kept under the new document id, and the bank's rejection reasons guide us.
    """
    updated = BankPolicy.from_dict(policy.to_dict())
    replaced = [r for r in updated.routes if r.basis == withdrawn]
    extracted = extracted or {}

    if withdrawn == policy.night_doc:
        start, end = _minutes(extracted.get("night_from")), _minutes(extracted.get("night_to"))
        if start is not None and end is not None:
            updated.night_window = [start, end]
        updated.night_doc = new_doc

    new_routes = []
    if extracted.get("is_freeze_rule"):
        for raw in extracted.get("routes") or []:
            if not isinstance(raw, dict):
                continue
            new_routes.append(
                Route(
                    basis=new_doc,
                    needs=[n for n in KNOWN_NEEDS if n in (raw.get("needs") or [])],
                    max_amount=_positive_int(raw.get("max_amount")),
                    per_request_max=_positive_int(raw.get("per_request_max")),
                    temporary_minutes=_positive_int(raw.get("temporary_minutes")),
                    confirm_report_above=_positive_int(raw.get("confirm_report_above")),
                )
            )
        if isinstance(extracted.get("single_request"), bool) and new_routes:
            updated.single_request = extracted["single_request"]
    if not new_routes:
        for route in replaced:
            route.basis = new_doc
        return updated
    if withdrawn == policy.night_doc and not replaced:
        return updated  # a channel rule never replaces the proof rules
    if len(new_routes) == 1 and new_routes[0].max_amount == new_routes[0].per_request_max:
        new_routes[0].max_amount = None  # a limit for one request was read as a total; the bank refuses if we are wrong
    kept = [r for r in updated.routes if r.basis != withdrawn]
    updated.routes = sorted(new_routes, key=lambda r: bool(r.temporary_minutes)) + kept
    return updated
