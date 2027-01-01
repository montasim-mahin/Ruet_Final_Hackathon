"""Every test run has its own empty database and no Gemini key, so it costs nothing and touches no real record."""
import asyncio
import os
import tempfile

_DIR = tempfile.mkdtemp(prefix="golden-hour-tests-")
os.environ.update(
    CITY_URL="http://city.test", CITY_KEY="test-key", GEMINI_API_KEYS="", GEMINI_API_KEY="", LOCALHOST_IS="",
    DB_PATH=f"{_DIR}/test.db", LOG_PATH=f"{_DIR}/test.log", JWT_SECRET="test-secret",
    ADMIN_USERNAME="admin", ADMIN_PASSWORD="admin-test", BCB_USERNAME="bcb", BCB_PASSWORD="bcb-test", NEON_USERNAME="neon", NEON_PASSWORD="neon-test",
)

import pytest  # noqa: E402

from backend.app import lab, llm, store  # noqa: E402
from backend.app.db import init_db  # noqa: E402

init_db()


class Outcome:
    def __init__(self, run_uid: str, city: lab.LabCity, asked: list):
        self.city, self.asked = city, asked
        self.message = store.one("SELECT * FROM case_messages WHERE run_uid = ?", run_uid)
        self.case = store.one("SELECT * FROM cases WHERE run_uid = ?", run_uid)
        self.steps = [s["step_type"] for s in store.rows("SELECT step_type FROM case_steps WHERE run_uid = ? ORDER BY id", run_uid)]
        self.failed_events = store.rows("SELECT * FROM events WHERE run_uid = ? AND processed != 1", run_uid)

    @property
    def held(self) -> dict:
        return {f["account_id"]: f["amount"] for f in self.city.freezes.values() if f["status"] == "ACTIVE"}


@pytest.fixture
def play(monkeypatch):
    """Plays one message through the real engine and the simulated city. `ai` maps a purpose to its answer; without it the AI is off."""
    monkeypatch.setattr(lab, "_STEP_SECONDS", 0.01)
    monkeypatch.setattr(lab, "_QUIET_SECONDS", 0.15)

    def run(text: str, answers=(), ai=None, **scene) -> Outcome:
        if ai is not None:
            async def ask(run_uid, case_id, model, contents, purpose, usable):
                answer = dict(ai[purpose.split(":")[0]])
                assert usable(answer), f"the test's own answer for {purpose} has a wrong shape"
                return answer
            monkeypatch.setattr(llm, "_ask_json", ask)

        async def go():
            run_uid, left, asked = lab.start("admin", lab.Scene(**scene), text, []), list(answers), []
            city = lab.city_of(run_uid)
            while not city.done:
                if city.questions:
                    asked.append(city.questions[0]["info"])
                    city.take_answer(left.pop(0) if left else "", [])
                await asyncio.sleep(0.02)
            return Outcome(run_uid, city, asked)

        return asyncio.run(asyncio.wait_for(go(), 15))

    return run
