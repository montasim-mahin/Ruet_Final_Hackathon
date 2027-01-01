import hmac
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from .config import BASE_DIR, CITY_KEY
from .db import init_db
from . import lab, llm
from .engine import accept_event, catch_up_active_runs, spawn
from .lab_routes import router as lab_router
from .logging_utils import logger
from .portal_routes import router as portal_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    lab.end_interrupted()
    logger.info("Golden Hour backend started. Running startup catch-up...")
    spawn(catch_up_active_runs())
    yield


app = FastAPI(title="Golden Hour Multi-Bank Fraud AI", lifespan=lifespan)

app.include_router(portal_router)
app.include_router(lab_router)


@app.get("/health")
async def health():
    return {"status": "ok", "llm": llm.status}


@app.post("/events")
async def receive_event(request: Request, authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not hmac.compare_digest(token.encode(), CITY_KEY.encode()):
        raise HTTPException(status_code=401, detail="Invalid CITY_KEY")
    try:
        accept_event(await request.json())
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(status_code=400, detail="This is not a Byte City event") from e
    return {"status": "accepted"}


# Serve React frontend build if available
_DIST_DIR = BASE_DIR / "frontend" / "dist"
if _DIST_DIR.exists():
    app.mount("/", StaticFiles(directory=str(_DIST_DIR), html=True), name="frontend")
