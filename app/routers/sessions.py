"""Session CRUD + lifecycle control."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..deps import require_user
from ..worker import get_worker
from bot.lighter_conn import get_market_cache
from bot.presets import PRESETS

router = APIRouter(prefix="/v1/sessions", tags=["sessions"])


class SessionConfig(BaseModel):
    preset: str = "maker"
    leverage: int = 30
    max_notional: str = "30"
    max_session_loss: str = "5"


class CreateSessionReq(BaseModel):
    account_index: int
    market_index: int
    capital: str = "2000"
    max_position: str = "1"
    mode: str = "live"
    config: SessionConfig = Field(default_factory=SessionConfig)


class StopResp(BaseModel):
    ok: bool = True


@router.post("")
async def create_session(req: CreateSessionReq, user: str = Depends(require_user)):
    creds = await db.list_credentials(user)
    if req.mode in ("live", "LIVE") and not any(c["account_index"] == req.account_index for c in creds):
        raise HTTPException(status_code=400, detail="no API credential connected for this account index")

    if req.config.preset not in PRESETS:
        raise HTTPException(status_code=400, detail=f"unknown preset {req.config.preset!r}")

    meta = await get_market_cache().get(req.market_index)
    if meta is None:
        raise HTTPException(status_code=400, detail=f"unknown market index {req.market_index}")

    try:
        max_notional = float(req.config.max_notional)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="max_notional must be a number")
    if max_notional < 25:
        raise HTTPException(status_code=400, detail="order size must be at least $25")

    api_key_index = next((c["api_key_index"] for c in creds if c["account_index"] == req.account_index), 0)
    session = await db.create_session(
        owner=user,
        account_index=req.account_index,
        api_key_index=api_key_index,
        market_index=req.market_index,
        symbol=meta.symbol,
        preset=req.config.preset,
        mode=req.mode,
        config=req.config.model_dump(),
    )
    return session


@router.get("")
async def list_sessions(user: str = Depends(require_user)):
    rows = await db.list_sessions(user)
    return serialize(rows)


@router.get("/{sid}")
async def get_session(sid: str, user: str = Depends(require_user)):
    row = await db.get_session(sid)
    if row is None or row["owner_address"] != user.lower():
        raise HTTPException(status_code=404, detail="session not found")
    return serialize([row])[0]


@router.post("/{sid}/start")
async def start_session(sid: str, user: str = Depends(require_user)):
    row = await db.get_session(sid)
    if row is None or row["owner_address"] != user.lower():
        raise HTTPException(status_code=404, detail="session not found")
    await get_worker().launch_session(row)
    return {"id": sid, "status": "RUNNING"}


@router.post("/{sid}/stop", response_model=StopResp)
async def stop_session(sid: str, user: str = Depends(require_user)):
    row = await db.get_session(sid)
    if row is None or row["owner_address"] != user.lower():
        raise HTTPException(status_code=404, detail="session not found")
    await get_worker().stop_session(sid, reason="manual")
    return StopResp()


@router.get("/{sid}/metrics")
async def session_metrics(sid: str, user: str = Depends(require_user)):
    row = await db.get_session(sid)
    if row is None or row["owner_address"] != user.lower():
        raise HTTPException(status_code=404, detail="session not found")
    metrics = db.session_metrics(row)
    metrics.setdefault("status", row["status"])
    metrics.setdefault("symbol", row["symbol"])
    metrics.setdefault("preset", row["preset"])
    return metrics


def serialize(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        out.append(
            {
                "id": r["id"],
                "account_index": r["account_index"],
                "market_index": r["market_index"],
                "symbol": r["symbol"],
                "preset": r["preset"],
                "mode": r["mode"],
                "status": r["status"],
                "error": r["error"],
                "created_at": r["created_at"],
                "started_at": r["started_at"],
                "stopped_at": r["stopped_at"],
                "config_json": r["config_json"],
                "metrics": db.session_metrics(r),
            }
        )
    return out
