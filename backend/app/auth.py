import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, Optional
from fastapi import Depends, Header, HTTPException
from .config import JWT_SECRET
from .db import tx


def create_token(payload: Dict[str, Any]) -> str:
    data = dict(payload)
    data["exp"] = int(time.time()) + 86400
    raw = base64.urlsafe_b64encode(json.dumps(data).encode("utf-8")).decode("utf-8")
    sig = hmac.new(JWT_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def decode_token(token: str) -> Dict[str, Any]:
    try:
        raw, sig = token.split(".", 1)
        expected = hmac.new(JWT_SECRET.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError("Invalid signature")
        data = json.loads(base64.urlsafe_b64decode(raw.encode("utf-8")).decode("utf-8"))
        if data.get("exp", 0) < time.time():
            raise ValueError("Expired")
        return data
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired token")


def get_current_user(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization.split(" ", 1)[1].strip()
    data = decode_token(token)
    with tx() as c:
        user = c.execute("SELECT username, role, bank, status FROM portal_users WHERE username = ?", (data["username"],)).fetchone()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    if user["status"] != "APPROVED":
        raise HTTPException(status_code=403, detail=f"Account status is {user['status']}")
    return dict(user)


def require_admin(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if user["role"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user
