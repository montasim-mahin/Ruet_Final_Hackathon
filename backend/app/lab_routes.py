"""The portal's "Test the AI" page. Every signed-in user sees only their own tests; the admin sees all."""
import base64
import binascii
import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import lab, store
from .auth import get_current_user
from .portal_routes import case_record

router = APIRouter(prefix="/api/lab", tags=["lab"])

_MAX_FILE = 4 * 1024 * 1024
_PER_HOUR = 60  # each test costs AI calls


class FileIn(BaseModel):
    name: str = Field(max_length=120)
    data: str = Field(max_length=_MAX_FILE * 4 // 3 + 8)  # base64


class TestReq(BaseModel):
    scene: lab.Scene
    text: str = Field(min_length=1, max_length=3000)
    files: List[FileIn] = Field(default=[], max_length=3)


class AnswerReq(BaseModel):
    text: str = Field("", max_length=3000)
    files: List[FileIn] = Field(default=[], max_length=3)


def _pdfs(files: List[FileIn]) -> List[Dict[str, Any]]:
    read = []
    for file in files:
        try:
            data = base64.b64decode(file.data, validate=True)
        except binascii.Error as e:
            raise HTTPException(status_code=400, detail=f"{file.name} did not arrive whole") from e
        if not data.startswith(b"%PDF"):
            raise HTTPException(status_code=400, detail=f"{file.name} is not a PDF file")
        read.append({"name": file.name, "data": data})
    return read


@router.post("/scene")
def show_scene(scene: lab.Scene, user: Dict[str, Any] = Depends(get_current_user)):
    return lab.LabCity(scene).records()


@router.post("/tests")
async def start_test(req: TestReq, user: Dict[str, Any] = Depends(get_current_user)):
    recent = store.one("SELECT COUNT(*) AS n FROM lab_tests WHERE username = ? AND created_at > datetime('now', '-1 hour')", user["username"])
    if recent["n"] >= _PER_HOUR or lab.active_count() >= lab.MAX_ACTIVE:
        raise HTTPException(status_code=429, detail="Too many tests at once. Finish one, or try again in a few minutes.")
    return {"id": lab.start(user["username"], req.scene, req.text, _pdfs(req.files)).removeprefix(store.TEST_RUN)}


@router.get("/tests")
def list_tests(user: Dict[str, Any] = Depends(get_current_user)):
    found = store.rows(
        """
        SELECT t.run_uid, t.message, r.run_id, m.intent, c.outcome FROM lab_tests t JOIN runs r USING (run_uid)
        LEFT JOIN case_messages m ON m.run_uid = t.run_uid LEFT JOIN cases c ON c.run_uid = t.run_uid
        WHERE t.username = ? ORDER BY t.rowid DESC LIMIT 12
        """, user["username"])
    return {"tests": [{"id": t.pop("run_uid").removeprefix(store.TEST_RUN), **t} for t in found]}


@router.get("/tests/{test_id}")
def read_test(test_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    run_uid = _own(test_id, user)
    test = store.one("SELECT t.message, r.run_id, r.status FROM lab_tests t JOIN runs r USING (run_uid) WHERE t.run_uid = ?", run_uid)
    message = store.one("SELECT intent, understood_json, reply_text FROM case_messages WHERE run_uid = ?", run_uid)
    case = store.one("SELECT c.*, r.run_id, r.status AS run_status FROM cases c JOIN runs r USING (run_uid) WHERE c.run_uid = ?", run_uid)
    city = lab.city_of(run_uid)
    question = city.questions[0]["info"] if city and city.questions else None
    return {
        "id": test_id, "run_id": test["run_id"], "message": test["message"], "scene": lab.scene_of(run_uid),
        "records": lab.LabCity(lab.Scene(**lab.scene_of(run_uid))).records(),
        "state": "WAITING" if question else "DONE" if test["status"] == "ENDED" else "WORKING",
        "question": question,
        "understood": json.loads(message["understood_json"]) if message else None,
        "reply": message["reply_text"] if message else "",
        "cost": store.one("SELECT COUNT(*) AS calls, COALESCE(SUM(cost_usd), 0) AS usd FROM llm_usage WHERE run_uid = ?", run_uid),
        "record": case_record(case, user) if case else None,
    }


@router.post("/tests/{test_id}/answer")
async def answer(test_id: str, req: AnswerReq, user: Dict[str, Any] = Depends(get_current_user)):
    city = lab.city_of(_own(test_id, user))
    if not city or not city.take_answer(req.text.strip(), _pdfs(req.files)):
        raise HTTPException(status_code=409, detail="No question is waiting for an answer")
    return {"status": "RECEIVED"}


def _own(test_id: str, user: Dict[str, Any]) -> str:
    run_uid = f"{store.TEST_RUN}{test_id}"
    if not store.may_see_test(user, run_uid):
        raise HTTPException(status_code=404, detail="Test not found")
    return run_uid
