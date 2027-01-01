"""Byte City API client. Reads are retried; writes report when their outcome is unknown."""
import asyncio
import time
from typing import Any, Dict, List, Optional

import httpx

from .config import CITY_KEY, CITY_URL
from .logging_utils import logger

_NETWORK_ERRORS = (httpx.TimeoutException, httpx.TransportError)
_READ_ATTEMPTS = 3
_DOCS_PAGE = 50
_REQUESTS_PER_SECOND = 8  # the city allows 10 for each run
_SLOW_DOWN_ATTEMPTS = 6
_TRANSFER_MAX_AGE = 600.0  # seconds
_REMEMBER_MAX = 2000


class _Pacer:
    """Spaces requests evenly for one run. Writes go before waiting reads: a freeze can't wait for a lookup."""

    def __init__(self, per_second: float):
        self._gap = 1.0 / per_second
        self._next = 0.0
        self._urgent = 0
        self._lock = asyncio.Lock()

    async def wait(self, urgent: bool) -> None:
        self._urgent += urgent
        try:
            while True:
                async with self._lock:
                    if urgent or not self._urgent:
                        now = time.monotonic()
                        slot = max(now, self._next)
                        self._next = slot + self._gap
                        await asyncio.sleep(slot - now)
                        return
                await asyncio.sleep(self._gap / 2)
        finally:
            self._urgent -= urgent


class CityUncertainError(Exception):
    """No answer: the request may or may not have worked."""


class CityUnavailableError(Exception):
    """The bank is down and the request did not happen."""


class CityRejectedError(Exception):
    """The city refused the request (4xx)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message


class CityClient:
    def __init__(self, base_url: str = CITY_URL, api_key: str = CITY_KEY):
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(10.0, connect=4.0),
            limits=httpx.Limits(max_connections=50),
        )
        self._pacers: Dict[str, _Pacer] = {}
        self._recent: Dict[str, Any] = {}  # path -> (when read, data)

    async def close(self):
        await self._client.aclose()

    async def _send(self, method: str, path: str, **kwargs) -> Any:
        scope = path.split("/")[3] if path.startswith("/v1/runs/") else "documents"
        pacer = self._pacers.setdefault(scope, _Pacer(_REQUESTS_PER_SECOND))
        try:
            for attempt in range(1, _SLOW_DOWN_ATTEMPTS + 1):
                await pacer.wait(urgent=method == "POST")
                resp = await self._client.request(method, path, **kwargs)
                if resp.status_code != 429 or attempt == _SLOW_DOWN_ATTEMPTS:
                    break
                await asyncio.sleep(0.5 * attempt)  # 429 means it did not happen, so sending it again is safe
        except httpx.ConnectError as e:
            raise CityUnavailableError(f"{method} {path}: cannot connect") from e
        except _NETWORK_ERRORS as e:
            raise CityUncertainError(f"{method} {path}: {type(e).__name__}") from e
        if resp.status_code == 503:
            raise CityUnavailableError(f"{method} {path}: 503")
        if resp.status_code >= 500:
            raise CityUncertainError(f"{method} {path}: {resp.status_code}")
        is_json = "application/json" in resp.headers.get("content-type", "")
        if resp.status_code >= 400:
            body = resp.json() if is_json else {}
            body = body if isinstance(body, dict) else {}
            logger.warning("City API %s %s -> %s %s", method, path, resp.status_code, body.get("error", ""))
            raise CityRejectedError(resp.status_code, body.get("error", ""), str(body.get("message", "")))
        return resp.json() if is_json else resp.content

    async def _get(self, path: str, **params) -> Any:
        for attempt in range(1, _READ_ATTEMPTS + 1):
            try:
                return await self._send("GET", path, params=params or None)
            except (CityUncertainError, CityUnavailableError):
                if attempt == _READ_ATTEMPTS:
                    raise
                await asyncio.sleep(0.4 * attempt)

    async def _post(self, path: str, body: Dict[str, Any], key: Optional[str] = None) -> Any:
        return await self._send("POST", path, json=body, headers={"Idempotency-Key": key} if key else None)

    async def connect_bank(self, run_id: str, bank: str, token: str) -> Dict[str, Any]:
        return await self._post(f"/v1/runs/{run_id}/banks/{bank}/connect", {"token": token})

    async def get_run(self, run_id: str) -> Dict[str, Any]:
        return await self._get(f"/v1/runs/{run_id}")

    async def get_inbox(self, run_id: str) -> Dict[str, Any]:
        return await self._get(f"/v1/runs/{run_id}/inbox")

    async def get_run_documents(self, run_id: str) -> List[Dict[str, Any]]:
        """Every page, not only the first."""
        documents: List[Dict[str, Any]] = []
        while True:
            page = await self._get(f"/v1/runs/{run_id}/documents", limit=_DOCS_PAGE, offset=len(documents))
            documents += page.get("documents", [])
            if not page.get("documents") or len(documents) >= page.get("total", 0):
                return documents

    async def download_file(self, run_id: str, file_id: str) -> bytes:
        return await self._get(f"/v1/runs/{run_id}/files/{file_id}")

    async def download_document(self, document_id: str) -> bytes:
        return await self._get(f"/v1/documents/{document_id}/file")

    async def download_url(self, url: str) -> bytes:
        """Only a path on the city itself, because the request carries our key."""
        if not url.startswith("/v1/"):
            raise ValueError("Refusing to send the city key to another address")
        return await self._get(url)

    def _remembered(self, path: str, max_age: float) -> Any:
        read_at, data = self._recent.get(path, (0.0, None))
        return data if data is not None and time.monotonic() - read_at <= max_age else None

    def _remember(self, path: str, data: Any) -> Any:
        now = time.monotonic()
        if len(self._recent) > _REMEMBER_MAX:
            self._recent = {p: r for p, r in self._recent.items() if now - r[0] <= _TRANSFER_MAX_AGE}
        self._recent[path] = (now, data)
        return data

    async def get_transfer(self, run_id: str, transfer_ref: str) -> Dict[str, Any]:
        """A transfer never changes, so it is read from the city once."""
        path = f"/v1/runs/{run_id}/transfers/{transfer_ref}"
        return self._remembered(path, _TRANSFER_MAX_AGE) or self._remember(path, await self._get(path))

    async def get_account(self, run_id: str, account_id: str) -> Dict[str, Any]:
        return await self._get(f"/v1/runs/{run_id}/accounts/{account_id}")

    async def get_account_transfers(self, run_id: str, account_id: str, max_age: float = 0) -> List[Dict[str, Any]]:
        """Always fresh, unless the caller can work with a list up to `max_age` seconds old."""
        path = f"/v1/runs/{run_id}/accounts/{account_id}/transfers"
        known = self._remembered(path, max_age) if max_age else None
        return known if known is not None else self._remember(path, (await self._get(path)).get("transfers", []))

    async def get_action(self, run_id: str, action_id: str) -> Dict[str, Any]:
        return await self._get(f"/v1/runs/{run_id}/actions/{action_id}")

    async def reply_message(self, run_id: str, message_id: str, message: str) -> Dict[str, Any]:
        return await self._post(f"/v1/runs/{run_id}/messages/{message_id}/reply", {"message": message})

    async def open_case(self, run_id: str, message_ids: List[str]) -> Dict[str, Any]:
        return await self._post(f"/v1/runs/{run_id}/cases", {"message_ids": message_ids})

    async def add_case_message(self, run_id: str, case_id: str, message_id: str) -> Dict[str, Any]:
        return await self._post(f"/v1/runs/{run_id}/cases/{case_id}/messages", {"message_id": message_id})

    async def start_action(self, run_id: str, case_id: str, payload: Dict[str, Any], key: str) -> Dict[str, Any]:
        return await self._post(f"/v1/runs/{run_id}/cases/{case_id}/actions", payload, key)

    async def close_case(self, run_id: str, case_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return await self._post(f"/v1/runs/{run_id}/cases/{case_id}/close", body)
