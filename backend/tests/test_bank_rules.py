"""What each bank needs before a freeze, and what a changed document may change."""
import pytest

from backend.app.bank_rules import Evidence, apply_rule_change, default_policy, plan_freeze

EVENING, NIGHT = "2027-01-01T20:00:00+06:00", "2027-01-01T23:45:00+06:00"
PREFIX = {"BCB": "BC", "DOEL": "DW", "NEON": "NB", "OHB": "OH", "SKY": "SK"}


def plan(bank, amount, at=EVENING, policy=None, **proof):
    return plan_freeze(policy or default_policy(bank), f"{PREFIX[bank]}-1", amount, at, Evidence(trace_ids=["TX-1"], **proof))


@pytest.mark.parametrize("bank, amount, proof, basis, missing", [
    ("BCB", 100_000, {}, "BC-M04", []), ("BCB", 150_000, {}, None, ["APPROVAL"]),
    ("BCB", 150_000, {"approval_id": "AP-1", "approved_amount": 150_000}, "BC-M04", []),
    ("NEON", 25_000, {}, "NB-M03", []), ("NEON", 40_000, {"statement_id": "ST-1"}, "NB-C14", []), ("NEON", 40_000, {"police_report_id": "F-1"}, "NB-M03", []),
    ("OHB", 5_000, {"account_checked": True}, "OH-M05", []), ("OHB", 5_000, {}, None, ["ACCOUNT_CHECK"]), ("SKY", 5_000, {}, None, ["STATEMENT"]),
])
def test_proof_for_each_bank(bank, amount, proof, basis, missing):
    requests, lacking = plan(bank, amount, **proof)
    assert [r["basis"] for r in requests] == ([basis] if basis else []) and (not missing or lacking == missing)


def test_a_large_amount_goes_in_several_requests_at_doel():
    requests, _ = plan("DOEL", 120_000)
    assert [r["amount"] for r in requests] == [50_000, 50_000, 20_000]


def test_old_harbour_has_a_night_channel():
    assert plan("OHB", 5_000, NIGHT, account_checked=True)[0][0]["channel"] == "NIGHT"
    assert "channel" not in plan("OHB", 5_000, account_checked=True)[0][0]


def test_nothing_is_frozen_without_a_traced_payment():
    assert plan_freeze(default_policy("DOEL"), "DW-1", 5_000, EVENING, Evidence(trace_ids=[])) == ([], [])


def test_a_new_document_changes_the_rule():
    new = apply_rule_change(default_policy("DOEL"), "DW-C11", "DW-C12", {"is_freeze_rule": True, "routes": [{"needs": ["STATEMENT"], "per_request_max": 30_000}]})
    requests, _ = plan("DOEL", 40_000, policy=new, statement_id="ST-1")
    assert [(r["basis"], r["amount"]) for r in requests] == [("DW-C12", 30_000), ("DW-C12", 10_000)]


@pytest.mark.parametrize("nonsense", [None, {}, {"is_freeze_rule": True, "routes": ["x", 5]}, {"is_freeze_rule": False, "routes": []}])
def test_an_unreadable_document_keeps_the_old_limits_under_the_new_id(nonsense):
    route = apply_rule_change(default_policy("DOEL"), "DW-C11", "DW-C12", nonsense).routes[0]
    assert (route.basis, route.per_request_max) == ("DW-C12", 50_000)
