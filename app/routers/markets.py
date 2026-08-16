"""Public config + market metadata."""
from __future__ import annotations

from fastapi import APIRouter

from ..config import get_settings
from bot.lighter_conn import get_market_cache

router = APIRouter(tags=["public"])


@router.get("/v1/public/config")
async def public_config():
    s = get_settings()
    return {
        "network": s.lighter_profile,
        "deployment": s.lighter_profile,
        "quote_asset": "USDG" if "robinhood" in s.lighter_profile else "USDC",
        "trading_enabled": s.trading_enabled,
        "builder_fee": {
            "collector_account_index": s.integrator_account_index,
            "fee_ticks": s.integrator_maker_fee_ticks,
            "bps": f"{s.integrator_maker_fee_ticks / 100:.4f}" if s.integrator_maker_fee_ticks else "0",
        },
        "walletconnect_project_id": s.walletconnect_project_id or None,
    }


@router.get("/v1/markets")
async def markets():
    return await get_market_cache().symbols()


@router.get("/v1/markets/{market_index}")
async def market(market_index: int):
    meta = await get_market_cache().get(market_index)
    if meta is None:
        return {"symbol": None, "market_index": market_index}
    return {
        "symbol": meta.symbol,
        "market_index": meta.market_index,
        "market_type": meta.market_type,
        "price_decimals": meta.price_decimals,
        "size_decimals": meta.size_decimals,
        "tick_size": str(meta.tick_size),
        "size_step": str(meta.size_step),
        "min_size": f"{meta.min_base_amount:.6f}",
        "initial_margin_fraction": str(meta.initial_margin_fraction),
    }
