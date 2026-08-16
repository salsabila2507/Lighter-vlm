"""Market-making math: fair value, adaptive spread, inventory skew, sizing.

All functions are pure and deterministic so they can be unit-tested.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Optional


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def microprice(bid: float, bid_size: float, ask: float, ask_size: float) -> float:
    tot = bid_size + ask_size
    if tot <= 0:
        return (bid + ask) / 2.0
    return (ask * bid_size + bid * ask_size) / tot


def fair_value(bid: float, bid_size: float, ask: float, ask_size: float, micro_weight: float) -> float:
    mid = (bid + ask) / 2.0
    micro = microprice(bid, bid_size, ask, ask_size)
    return micro_weight * micro + (1.0 - micro_weight) * mid


def round_to_tick(price: float, tick: float, decimals: int) -> float:
    if tick <= 0:
        return round(price, decimals)
    return round(round(price / tick) * tick, decimals)


def log_returns_std(mid_samples: list[float]) -> float:
    """Std of log returns across consecutive mids."""
    if len(mid_samples) < 4:
        return 0.0
    returns = []
    prev = mid_samples[0]
    for m in mid_samples[1:]:
        if prev > 0 and m > 0:
            returns.append(math.log(m / prev))
        prev = m
    if len(returns) < 3:
        return 0.0
    return statistics.stdev(returns)


def cvd_ratio(trades) -> float:
    """Signed trade-flow ratio in [-1, 1]. Taker buys push toward +1."""
    total = 0.0
    signed = 0.0
    for t in trades:
        try:
            size = float(t.get("size") or 0)
            # is_maker_ask True => taker was the bid (buyer) => upward pressure
            sign = 1.0 if t.get("is_maker_ask") else -1.0
        except (TypeError, ValueError):
            continue
        total += abs(size)
        signed += sign * abs(size)
    if total <= 0:
        return 0.0
    return clamp(signed / total, -1.0, 1.0)


def book_imbalance(bid_size: float, ask_size: float) -> float:
    tot = bid_size + ask_size
    if tot <= 0:
        return 0.0
    return (bid_size - ask_size) / tot


@dataclass
class StrategyParams:
    base_half_bps: float = 4.0
    vol_cover: float = 1.0
    tox_sensitivity: float = 1.0
    max_half_bps: float = 60.0
    skew_scale: float = 0.5
    hard_limit_ratio: float = 0.90
    max_side_ratio: float = 0.5  # per-side share of max_notional
    min_quote_notional: float = 1.0
    micro_weight: float = 0.5


@dataclass
class MarketState:
    mid_samples: list[float]
    trades: list
    best_bid: Optional[float]
    best_bid_size: float
    best_ask: Optional[float]
    best_ask_size: float
    bid_size_at_best: float
    ask_size_at_best: float
    position_base: float = 0.0  # signed base position


@dataclass
class QuoteSpec:
    fair: float
    half_spread: float
    skew: float
    bid_price: Optional[float]
    bid_size: Optional[float]
    ask_price: Optional[float]
    ask_size: Optional[float]
    bid_reduce_only: bool = False
    ask_reduce_only: bool = False


def compute_quotes(
    p: StrategyParams,
    st: MarketState,
    *,
    tick: float,
    size_step: float,
    min_base: float,
    price_decimals: int,
    mid: float,
    max_notional: float,
) -> QuoteSpec:
    """Compute desired bid/ask prices + sizes given state.

    Returns None price/size when that side must not be quoted.
    """
    if st.best_bid is None or st.best_ask is None or st.best_ask <= st.best_bid:
        return QuoteSpec(fair=mid, half_spread=0.0, skew=0.0,
                         bid_price=None, bid_size=None,
                         ask_price=None, ask_size=None)

    fair = fair_value(st.best_bid, st.best_bid_size, st.best_ask, st.best_ask_size, p.micro_weight)

    # --- adaptive half-spread -------------------------------------------------
    base_half = mid * p.base_half_bps / 1e4
    vol = log_returns_std(st.mid_samples)
    vol_half = vol * p.vol_cover * mid  # per-obs std is a relative move; scale to price
    half = max(base_half, vol_half)

    tox = 0.5 * abs(cvd_ratio(st.trades)) + 0.5 * abs(
        book_imbalance(st.bid_size_at_best, st.ask_size_at_best)
    )
    half *= 1.0 + p.tox_sensitivity * tox

    max_half = mid * p.max_half_bps / 1e4
    half = clamp(half, base_half * 0.5, max_half)

    # --- inventory skew ---------------------------------------------------------
    pos_value = abs(st.position_base) * mid
    max_pos_base = max_notional / mid if mid > 0 else 0.0
    skew = clamp(st.position_base / max_pos_base, -1.0, 1.0) if max_pos_base > 0 else 0.0
    skew_amt = p.skew_scale * skew  # >0 when long: push ask tighter, bid wider

    bid_px = fair - half * (1.0 + skew_amt)
    ask_px = fair + half * (1.0 - skew_amt)

    # never cross the book with a maker quote
    bid_px = min(bid_px, st.best_ask - tick) if st.best_ask - tick > 0 else bid_px
    ask_px = max(ask_px, st.best_bid + tick)

    bid_px = round_to_tick(bid_px, tick, price_decimals)
    ask_px = round_to_tick(ask_px, tick, price_decimals)

    # never let tick rounding collapse the quote
    if bid_px >= ask_px:
        bid_px = round_to_tick(bid_px - tick, tick, price_decimals)
        ask_px = round_to_tick(ask_px + tick, tick, price_decimals)
        bid_px = min(bid_px, st.best_ask - tick) if st.best_ask - tick > 0 else bid_px
        ask_px = max(ask_px, st.best_bid + tick)

    # --- sizing -----------------------------------------------------------------
    headroom = max(0.0, max_notional - pos_value)
    at_limit = pos_value >= max_notional * p.hard_limit_ratio

    bid_notional = ask_notional = 0.0
    bid_ro = ask_ro = False
    if at_limit and max_pos_base > 0:
        # reducing-side-only at the hard limit
        if st.position_base > 0:
            ask_notional = headroom
            ask_ro = True
        elif st.position_base < 0:
            bid_notional = headroom
            bid_ro = True
    else:
        side_cap = max_notional * p.max_side_ratio
        half_head = headroom / 2.0
        bid_notional = min(half_head, side_cap)
        ask_notional = min(half_head, side_cap)

    def _size(notional: float, price: float) -> float | None:
        if notional < p.min_quote_notional or price <= 0:
            return None
        raw = notional / price
        steps = math.floor(raw / size_step) if size_step > 0 else raw
        size = steps * size_step
        size = round(size, 8)
        if size < min_base:
            return None
        return size

    bid_size = _size(bid_notional, bid_px) if bid_px else None
    ask_size = _size(ask_notional, ask_px) if ask_px else None

    return QuoteSpec(
        fair=fair,
        half_spread=half,
        skew=skew,
        bid_price=bid_px,
        bid_size=bid_size,
        bid_reduce_only=bid_ro,
        ask_price=ask_px,
        ask_size=ask_size,
        ask_reduce_only=ask_ro,
    )
