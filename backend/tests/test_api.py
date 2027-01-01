"""The event API and the portal, as others see them."""
import logging

import pytest
from fastapi.testclient import TestClient

from backend.app import engine, portal_routes, store
from backend.app.login_guard import MAX_FAILURES, WINDOW_SECONDS, LoginGuard
from backend.app.logging_utils import scrub_pii
from backend.app.main import app

CITY = {"Authorization": "Bearer test-key"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(portal_routes, "_guard", LoginGuard())
    handled = []

    async def note(run_uid, ev):
        handled.append((run_uid, ev["n"]))
    monkeypatch.setattr(engine, "process_event", note)
    with TestClient(app) as c:
        c.handled = handled
        yield c


def event(n=1, run="R-900", kind="TRANSFER_SEEN", **more):
    return {"run_id": run, "n": n, "kind": kind, "at": "2027-01-01T23:00:00+06:00", **more}


def sign_in(client, user="bcb", password="bcb-test"):
    return {"Authorization": "Bearer " + client.post("/api/auth/login", json={"username": user, "password": password}).json()["token"]}


def test_only_the_city_may_send_events(client):
    assert client.post("/events", json=event()).status_code == 401
    assert client.post("/events", json=event(), headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/events", content=b"{", headers=CITY).status_code == 400


def test_an_event_that_arrives_twice_is_handled_once(client):
    for _ in range(3):
        assert client.post("/events", json=event(5, "R-901"), headers=CITY).status_code == 200
    assert len(client.handled) == 1


def test_a_reused_run_id_is_a_new_run(client):
    client.post("/events", json=event(1, "R-902", bank="BCB"), headers=CITY)
    client.post("/events", json=event(1, "R-902", bank="NEON"), headers=CITY)
    assert len({uid for uid, _ in client.handled}) == 2


def test_wrong_passwords_close_the_login_for_ten_minutes(client):
    bad = {"username": "neon", "password": "no"}
    assert [client.post("/api/auth/login", json=bad).status_code for _ in range(MAX_FAILURES + 1)] == [401] * MAX_FAILURES + [429]
    assert client.post("/api/auth/login", json={"username": "NEON", "password": "neon-test"}).status_code == 429
    assert sign_in(client)  # somebody else is not affected


def test_the_login_opens_again_and_a_right_password_clears_the_count():
    now = [0.0]
    guard, who = LoginGuard(lambda: now[0]), ("u", "ip")
    for _ in range(MAX_FAILURES - 1):
        guard.failed(who)
    guard.succeeded(who)
    guard.failed(who)
    assert guard.seconds_to_wait(who) == 0
    for _ in range(MAX_FAILURES - 1):
        guard.failed(who)
    assert guard.seconds_to_wait(who) > WINDOW_SECONDS - 2 and guard.seconds_to_wait(("u", "other ip")) == 0
    now[0] = WINDOW_SECONDS + 1
    assert guard.seconds_to_wait(who) == 0


def test_a_bank_sees_only_its_own(client):
    bank = sign_in(client)
    assert client.get("/api/portal/cases").status_code == 401
    assert client.get("/api/admin/overview", headers=bank).status_code == 403
    assert client.get("/api/admin/overview", headers=sign_in(client, "admin", "admin-test")).status_code == 200


def test_a_suspended_bank_is_out_at_once(client):
    bank, admin = sign_in(client), sign_in(client, "admin", "admin-test")
    client.post("/api/admin/banks/bcb/suspend", headers=admin)
    try:
        assert client.get("/api/portal/cases", headers=bank).status_code == 403
    finally:
        client.post("/api/admin/banks/bcb/approve", headers=admin)
    assert client.get("/api/portal/cases", headers=bank).status_code == 200


def test_a_test_is_private_and_never_among_real_cases(client):
    store.run("INSERT INTO runs (run_uid, city_url, run_id, epoch, status) VALUES ('test::p1', 'test', 'T-1', 1, 'ENDED')")
    store.run("INSERT INTO lab_tests (run_uid, username, scene_json, message) VALUES ('test::p1', 'bcb', '{}', 'hi')")
    store.run("INSERT INTO cases (run_uid, case_id, caller_bank) VALUES ('test::p1', 'K-1', 'BCB')")
    assert client.get("/api/lab/tests/p1", headers=sign_in(client)).status_code == 200
    other = sign_in(client, "neon", "neon-test")
    assert client.get("/api/lab/tests/p1", headers=other).status_code == 404
    assert client.get("/api/portal/cases/test::p1/K-1", headers=other).status_code == 403
    assert not any(c["run_uid"].startswith("test::") for c in client.get("/api/portal/cases", headers=sign_in(client)).json()["cases"])


def test_corrections_about_a_test_stay_in_tests():
    store.run("INSERT INTO officer_corrections (bank, run_uid, case_id, officer_user, wrong_decision, correction_note) VALUES ('SKY', 'test::x', 'K-1', 'u', 'w', 'n')")
    assert store.corrections_for("SKY", "test::y") and not store.corrections_for("SKY", "http://city::R-1::1")


@pytest.mark.parametrize("phone", ["01712345678", "+8801712345678", "0171-234 5678", "০১৭১২৩৪৫৬৭৮"])
def test_phone_numbers_never_reach_a_log(phone):
    assert "REDACTED" in scrub_pii(f"call {phone} now")
    assert all(any(type(f).__name__ == "PIIScrubFilter" for f in h.filters) for h in logging.getLogger("golden_hour").handlers)
