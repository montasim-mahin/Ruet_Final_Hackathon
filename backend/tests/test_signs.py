"""The score of a receiving account, on the shapes we saw in Test Runner runs."""
from datetime import datetime, timedelta

import pytest

from backend.app import assess

AT = datetime.fromisoformat("2027-01-01T23:10:00+06:00")
HOP = {"from_account": "BC-1", "to_account": "DW-9", "tainted_amount": 20_000, "transfer_ref": "TX-1"}


def score(kind="PERSONAL", normal=7_000, got=20_000, passed_on=0, senders=1, sim_days=None, trader=False, dealt=0, opened="2023-01-01"):
    months = [{"month": f"2026-{m:02}", "in": normal, "out": normal, "count": 9} for m in range(7, 13)] if normal else []
    account = {"account_id": "DW-9", "type": kind, "opened": opened, "monthly": months, "sim_changed": (AT - timedelta(days=sim_days)).isoformat() if sim_days is not None else None}
    moves = [{"ref": f"TX-{i}", "dir": "IN", "amount": got // senders, "other": f"NB-{i}", "at": AT.isoformat()} for i in range(senders)]
    moves += [{"ref": "TX-OUT", "dir": "OUT", "amount": passed_on, "other": "CASH", "at": (AT + timedelta(minutes=9)).isoformat()}] if passed_on else []
    receiver = assess.Receiver("DW-9", dealt_before=[{}] * dealt, established_trader=trader)
    receiver.signs = assess._signs(receiver, account, moves, HOP, got, AT)
    return receiver


@pytest.mark.parametrize("signs", [
    dict(kind="STUDENT", normal=5_000, got=20_000), dict(kind="SALARY", normal=11_400, got=18_650, passed_on=5_000),
    dict(kind="SALARY", normal=24_250, got=130_250, sim_days=1), dict(kind="PERSONAL", normal=7_123, got=28_725, senders=4),
    dict(kind="STUDENT", normal=6_480, got=20_700, passed_on=20_691),
])
def test_thieves_score_high(signs):
    assert score(**signs).score >= assess.STRONG


@pytest.mark.parametrize("signs", [
    dict(kind="BUSINESS", normal=48_555, got=19_226, trader=True, dealt=4), dict(kind="BUSINESS", normal=28_728, got=4_270, senders=7, trader=True),
    dict(kind="BUSINESS", normal=26_921, got=3_314, senders=4, opened="2026-12-03", dealt=1), dict(kind="PERSONAL", normal=30_000, got=900),
])
def test_honest_accounts_score_low(signs):
    assert score(**signs).score < assess.SOME


def test_every_point_has_a_reason():
    found = score(got=40_000, passed_on=15_000, sim_days=3, senders=5)
    assert found.score == sum(s["points"] for s in found.signs) == 7 and all(s["text"] for s in found.signs)


def test_an_old_sim_change_is_no_sign():
    assert score(got=100, sim_days=30).signs == []


def test_records_alone_never_call_anyone_honest_or_freeze_on_weak_signs():
    assert assess.verdict_without_ai(score(got=100)) is None
    assert assess.verdict_without_ai(score(got=8_000)) is None
    assert assess.verdict_without_ai(score(got=40_000, dealt=0))["verdict"] == "THEFT"
