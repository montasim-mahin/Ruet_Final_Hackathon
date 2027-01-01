"""Sends actions to the city so that a lost answer never becomes a second freeze or a forgotten one."""
import asyncio
import json
import uuid
from typing import Any, Dict, Optional

from . import store
from .city_client import CityClient, CityRejectedError, CityUnavailableError, CityUncertainError
from .logging_utils import logger

_ATTEMPTS = 3


async def dispatch(
    city: CityClient, run_uid: str, run_id: str, case_id: str, payload: Dict[str, Any], at: str
) -> Optional[str]:
    """Outbox pattern: the intent is saved first, and its id is the Idempotency-Key of every attempt."""
    key = f"INTENT-{uuid.uuid4().hex}"
    store.run(
        """
        INSERT INTO actions (run_uid, action_id, case_id, action_type, account_id, amount, status, payload_json)
        VALUES (?, ?, ?, ?, ?, ?, 'INTENT', ?)
        """,
        run_uid, key, case_id, payload["type"], payload.get("account_id"), payload.get("amount", 0), json.dumps(payload),
    )
    return await _send(city, run_uid, run_id, case_id, key, payload, at)


async def resume_unsettled(city: CityClient, run_uid: str, run_id: str, case_id: str, at: str) -> None:
    """Actions whose fate is unknown after a timeout, a bank outage or our own restart."""
    for action in store.actions_of(run_uid, case_id):
        if action["status"] in ("INTENT", "UNKNOWN", "UNAVAILABLE"):
            uncertain = action["status"] != "UNAVAILABLE"
            await _send(city, run_uid, run_id, case_id, action["action_id"], action["payload"], at, uncertain)


async def _send(
    city: CityClient, run_uid: str, run_id: str, case_id: str, key: str, payload: Dict[str, Any], at: str, uncertain: bool = False
) -> Optional[str]:
    kind = payload["type"]
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            if uncertain:
                found = await _find_lost_action(city, run_uid, run_id, case_id, kind)
                if found:
                    _settle(run_uid, key, found, "PENDING", {"action_id": found})
                    store.record_step(run_uid, case_id, at, f"ACTION_{kind}", f"The bank had received {kind} although it didn't answer")
                    return found
            res = await city.start_action(run_id, case_id, payload, key)
            _settle(run_uid, key, res["action_id"], "PENDING", res)
            target = payload.get("account_id") or payload.get("freeze_id") or payload.get("info", "")
            amount = f" for {payload['amount']} Tk" if payload.get("amount") else ""
            store.record_step(
                run_uid, case_id, at, f"ACTION_{kind}", f"Sent {kind} on {target}{amount}",
                evidence=payload.get("evidence"), basis_doc=payload.get("basis", ""), result=res,
            )
            return res["action_id"]
        except CityUncertainError as e:
            uncertain, status, error = True, "UNKNOWN", str(e)
        except CityUnavailableError as e:
            status, error = "UNAVAILABLE", str(e)
        except CityRejectedError as e:
            _settle(run_uid, key, key, "FAILED", {"error": e.code, "message": e.message})
            store.record_step(run_uid, case_id, at, f"ACTION_{kind}_ERROR", f"The city refused {kind}: {e.code}")
            return None
        _settle(run_uid, key, key, status, {"error": error})
        await asyncio.sleep(attempt)
    store.record_step(
        run_uid, case_id, at, f"ACTION_{kind}_{status}", f"No answer for {kind} after {_ATTEMPTS} attempts; it is checked again soon",
        uncertainty="The request may or may not have worked" if uncertain else "The bank is down",
    )
    return None


async def _find_lost_action(city: CityClient, run_uid: str, run_id: str, case_id: str, kind: str) -> Optional[str]:
    """The city's case lists every action it accepted. One of this type that we don't know is the lost one."""
    run = await city.get_run(run_id)
    listed = next((c["action_ids"] for c in run.get("cases", []) if c["case_id"] == case_id), [])
    known = {a["action_id"] for a in store.actions_of(run_uid, case_id)}
    for action_id in listed:
        if action_id not in known and (await city.get_action(run_id, action_id))["type"] == kind:
            return action_id
    return None


def _settle(run_uid: str, key: str, action_id: str, status: str, result: Dict[str, Any]) -> None:
    store.run(
        "UPDATE actions SET action_id = ?, status = ?, result_json = ?, updated_at = CURRENT_TIMESTAMP WHERE run_uid = ? AND action_id = ?",
        action_id, status, json.dumps(result), run_uid, key,
    )
    if status not in ("PENDING",):
        logger.warning("Action %s is %s", key[:15], status)
