"""Aggregate metrics across the user's sessions."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from .. import db
from ..deps import require_user

router = APIRouter(prefix="/v1/metrics", tags=["metrics"])


@router.get("/overall")
async def overall(user: str = Depends(require_user)):
    rows = await db.list_sessions(user)
    volume = 0.0
    net_pnl = 0.0
    fees = 0.0
    fills = 0
    by_asset: dict[str, dict] = {}

    for r in rows:
        m = db.session_metrics(r)
        if not m:
            continue
        volume += float(m.get("volume") or 0)
        net_pnl += float(m.get("net_pnl") or 0)
        fees += float(m.get("fees") or 0)
        fills += int(m.get("fill_count") or 0)
        sym = r["symbol"] or "?"
        a = by_asset.setdefault(sym, {"symbol": sym, "volume": 0.0, "fills": 0, "fees": 0.0})
        a["volume"] += float(m.get("volume") or 0)
        a["fills"] += int(m.get("fill_count") or 0)
        a["fees"] += float(m.get("fees") or 0)

    cpm = (fees / volume * 1e6) if volume > 0 else 0.0
    return {
        "volume": volume,
        "net_pnl": net_pnl,
        "fees": fees,
        "cpm": cpm,
        "fills": fills,
        "assets": [
            {
                "symbol": a["symbol"],
                "fills": a["fills"],
                "volume": a["volume"],
                "cpm": (a["fees"] / a["volume"] * 1e6) if a["volume"] > 0 else 0.0,
            }
            for a in by_asset.values()
        ],
    }
