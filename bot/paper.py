"""Embedded paper broker: simulates post-only market making fills.

We only get filled when the live tape actually trades through our resting
quote (like a real maker), so the demo behaves like the live engine.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .strategy import clamp


@dataclass
class PaperOrder:
    side: str          # "bid" | "ask"
    price: float
    size: float
    remaining: float


@dataclass
class PaperState:
    orders: dict[int, PaperOrder] = field(default_factory=dict)
    position: float = 0.0
    avg_entry: float = 0.0
    realized_pnl: float = 0.0
    fees: float = 0.0
    volume: float = 0.0
    fills: list[dict] = field(default_factory=list)
    initial_collateral: float = 500.0
    maker_fee_frac: float = 0.0  # integrator maker fee as fraction


def _apply_fill(ps: PaperState, cidx: int, side: str, price: float, size: float, fee_frac: float) -> None:
    if size <= 0:
        return
    signed = size if side == "bid" else -size
    q = ps.position
    avg = ps.avg_entry
    realized = 0.0

    if q >= 0:
        if signed >= 0:
            # add to long / open
            ps.position = q + signed
            ps.avg_entry = (q * avg + signed * price) / (q + signed) if (q + signed) else 0.0
        else:
            # reduce long
            close = min(q, -signed)
            realized += (price - avg) * close
            rem = -signed - close
            if rem > 0:
                ps.avg_entry = price
                ps.position = -rem
            else:
                ps.position = q + signed
                ps.avg_entry = avg if ps.position > 0 else 0.0
    else:
        if signed <= 0:
            # add to short
            ps.position = q + signed
            ps.avg_entry = (abs(q) * avg + signed * -price) / abs(q + signed) if (q + signed) else 0.0
            # note: for short avg_entry is stored as positive entry price
            ps.avg_entry = abs(ps.avg_entry)
        else:
            # reduce short
            close = min(-q, signed)
            realized += (avg - price) * close
            rem = signed - close
            if rem > 0:
                ps.avg_entry = price
                ps.position = rem
            else:
                ps.position = q + signed
                ps.avg_entry = avg if ps.position < 0 else 0.0

    ps.realized_pnl += realized
    notional = size * price
    fee = notional * fee_frac
    ps.fees += fee
    ps.realized_pnl -= fee
    ps.volume += notional
    ps.fills.append(
        {
            "price": price,
            "size": size,
            "side": side,
            "usd_amount": notional,
            "fee": fee,
            "realized_pnl": realized,
            "ts": int(time.time() * 1000),
        }
    )
    ps.orders[cidx].remaining -= size


def submit(ps: PaperState, cidx: int, side: str, price: float, size: float) -> None:
    ps.orders[cidx] = PaperOrder(side=side, price=price, size=size, remaining=size)


def cancel(ps: PaperState, cidx: int) -> None:
    ps.orders.pop(cidx, None)


def match_trade(ps: PaperState, trade: dict, maker_fee_frac: float) -> list[dict]:
    """Match one live trade against resting quotes. Returns new fills."""
    try:
        tprice = float(trade["price"])
        tsize = float(trade["size"])
        is_maker_ask = bool(trade.get("is_maker_ask"))
    except (KeyError, TypeError, ValueError):
        return []

    fills = []
    if not is_maker_ask:
        # taker bought -> sweeps resting bids
        for cidx, order in list(ps.orders.items()):
            if order.side != "bid" or order.remaining <= 0:
                continue
            if order.price < tprice:
                continue
            fill = min(order.remaining, tsize)
            if fill > 0:
                _apply_fill(ps, cidx, "bid", order.price, fill, maker_fee_frac)
                fills.append({"cidx": cidx, "price": order.price, "size": fill, "side": "bid"})
    else:
        # taker sold -> sweeps resting asks
        for cidx, order in list(ps.orders.items()):
            if order.side != "ask" or order.remaining <= 0:
                continue
            if order.price > tprice:
                continue
            fill = min(order.remaining, tsize)
            if fill > 0:
                _apply_fill(ps, cidx, "ask", order.price, fill, maker_fee_frac)
                fills.append({"cidx": cidx, "price": order.price, "size": fill, "side": "ask"})
    return fills


def unrealized_pnl(ps: PaperState, mark: float) -> float:
    if ps.position == 0 or mark <= 0:
        return 0.0
    if ps.position > 0:
        return (mark - ps.avg_entry) * ps.position
    return (ps.avg_entry - mark) * abs(ps.position)
