"""Unit tests for the market-making math."""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.paper import PaperState, cancel, match_trade, submit, unrealized_pnl
from bot.strategy import (
    MarketState,
    StrategyParams,
    book_imbalance,
    compute_quotes,
    cvd_ratio,
    fair_value,
    log_returns_std,
    microprice,
    round_to_tick,
)


def test_microprice_weights_by_opposite_size():
    # large bid pool => microprice pulled toward the ask
    micro = microprice(bid=100, bid_size=10, ask=101, ask_size=1)
    assert 100 < micro < 101
    assert micro > 100.5
    # large ask pool => pulled toward the bid
    micro2 = microprice(bid=100, bid_size=1, ask=101, ask_size=10)
    assert 100 < micro2 < 101
    assert micro2 < 100.5


def test_fair_value_blends_mid_and_micro():
    fair = fair_value(100, 10, 101, 1, micro_weight=0.5)
    mid = 100.5
    micro = microprice(100, 10, 101, 1)
    assert abs(fair - (0.5 * mid + 0.5 * micro)) < 1e-9


def test_round_to_tick():
    assert round_to_tick(100.53, 0.1, 1) == 100.5
    assert round_to_tick(100.56, 0.1, 1) == 100.6
    assert round_to_tick(1234.5678, 0.01, 2) == 1234.57


def test_log_returns_std_flat_is_zero():
    assert log_returns_std([100.0] * 10) == 0.0


def test_cvd_ratio():
    # taker buys (is_maker_ask True) -> positive
    trades = [
        {"size": "1.0", "is_maker_ask": True},
        {"size": "1.0", "is_maker_ask": True},
        {"size": "2.0", "is_maker_ask": False},
    ]
    assert abs(cvd_ratio(trades)) < 1e-9  # 2 up - 2 down = 0
    trades2 = [{"size": "1.0", "is_maker_ask": True}]
    assert cvd_ratio(trades2) == 1.0
    assert cvd_ratio([]) == 0.0


def test_book_imbalance():
    assert abs(book_imbalance(10, 5) - (1 / 3)) < 1e-9
    assert book_imbalance(0, 0) == 0.0


def test_compute_quotes_basic():
    p = StrategyParams(base_half_bps=5.0)
    st = MarketState(
        mid_samples=[100.0] * 10,
        trades=[],
        best_bid=99.9,
        best_bid_size=5.0,
        best_ask=100.1,
        best_ask_size=5.0,
        bid_size_at_best=5.0,
        ask_size_at_best=5.0,
        position_base=0.0,
    )
    q = compute_quotes(
        p, st, tick=0.1, size_step=0.01, min_base=0.01, price_decimals=1,
        mid=100.0, max_notional=100.0,
    )
    assert q.bid_price is not None and q.ask_price is not None
    assert q.bid_price < 100.0 < q.ask_price
    assert q.bid_size is not None and q.bid_size > 0
    assert q.bid_reduce_only is False and q.ask_reduce_only is False
    # spread in dollars equals base half (5bps = 0.0005 of 100 = 0.05 each side)
    assert 99.85 <= q.bid_price <= 99.95
    assert 100.05 <= q.ask_price <= 100.15


def test_compute_quotes_inventory_skew():
    p = StrategyParams(base_half_bps=5.0, skew_scale=1.0)
    st = MarketState(
        mid_samples=[100.0] * 10,
        trades=[],
        best_bid=99.9,
        best_bid_size=5.0,
        best_ask=100.1,
        best_ask_size=5.0,
        bid_size_at_best=5.0,
        ask_size_at_best=5.0,
        position_base=0.5,  # long
    )
    q = compute_quotes(
        p, st, tick=0.1, size_step=0.01, min_base=0.01, price_decimals=1,
        mid=100.0, max_notional=100.0,
    )
    # long: ask should be tighter than bid (relative to fair)
    assert (100.0 - q.bid_price) > (q.ask_price - 100.0)


def test_compute_quotes_reduce_only_at_limit():
    p = StrategyParams(base_half_bps=5.0, hard_limit_ratio=0.9)
    st = MarketState(
        mid_samples=[100.0] * 10,
        trades=[],
        best_bid=99.9,
        best_bid_size=5.0,
        best_ask=100.1,
        best_ask_size=5.0,
        bid_size_at_best=5.0,
        ask_size_at_best=5.0,
        position_base=0.95,  # near hard limit long
    )
    q = compute_quotes(
        p, st, tick=0.1, size_step=0.01, min_base=0.01, price_decimals=1,
        mid=100.0, max_notional=100.0,
    )
    assert q.bid_size is None
    assert q.ask_size is not None
    assert q.ask_reduce_only is True


def test_volatility_expands_spread():
    p = StrategyParams(base_half_bps=2.0, vol_cover=5.0)
    volatile = [100.0 + (0.2 if i % 2 else -0.2) for i in range(20)]
    st = MarketState(
        mid_samples=volatile,
        trades=[],
        best_bid=99.8, best_bid_size=5.0,
        best_ask=100.2, best_ask_size=5.0,
        bid_size_at_best=5.0, ask_size_at_best=5.0,
        position_base=0.0,
    )
    q = compute_quotes(
        p, st, tick=0.01, size_step=0.01, min_base=0.01, price_decimals=2,
        mid=100.0, max_notional=100.0,
    )
    # spread must be wider than base 2bps (0.02 each side => 0.04 total)
    assert (q.ask_price - q.bid_price) > 0.05


def test_toxicity_expands_spread():
    p = StrategyParams(base_half_bps=3.0, tox_sensitivity=3.0)
    one_sided = [{"size": "5.0", "is_maker_ask": True}] * 10  # all buys
    st = MarketState(
        mid_samples=[100.0] * 10,
        trades=one_sided,
        best_bid=99.9, best_bid_size=5.0,
        best_ask=100.1, best_ask_size=5.0,
        bid_size_at_best=5.0, ask_size_at_best=5.0,
        position_base=0.0,
    )
    q = compute_quotes(
        p, st, tick=0.01, size_step=0.01, min_base=0.01, price_decimals=2,
        mid=100.0, max_notional=100.0,
    )
    # 3bps base => 0.03 each side; with tox it must be wider
    assert (q.ask_price - q.bid_price) > 0.06


def test_compute_quotes_empty_book():
    p = StrategyParams()
    st = MarketState(mid_samples=[], trades=[], best_bid=None, best_bid_size=0,
                     best_ask=None, best_ask_size=0, bid_size_at_best=0,
                     ask_size_at_best=0, position_base=0.0)
    q = compute_quotes(p, st, tick=0.1, size_step=0.01, min_base=0.01,
                       price_decimals=1, mid=100.0, max_notional=100.0)
    assert q.bid_price is None and q.ask_price is None


def test_paper_buy_then_sell_realizes_spread():
    ps = PaperState()
    submit(ps, 1, "bid", 99.0, 1.0)
    match_trade(ps, {"price": "99.0", "size": "1.0", "is_maker_ask": False}, 0.0)
    assert ps.position == 1.0
    assert abs(ps.avg_entry - 99.0) < 1e-9
    submit(ps, 2, "ask", 101.0, 1.0)
    match_trade(ps, {"price": "101.0", "size": "1.0", "is_maker_ask": True}, 0.0)
    assert ps.position == 0.0
    assert abs(ps.realized_pnl - 2.0) < 1e-9


def test_paper_partial_fill():
    ps = PaperState()
    submit(ps, 1, "bid", 99.0, 10.0)
    match_trade(ps, {"price": "99.0", "size": "4.0", "is_maker_ask": False}, 0.0)
    assert ps.position == 4.0
    assert ps.orders[1].remaining == 6.0


def test_paper_no_fill_above_bid():
    ps = PaperState()
    submit(ps, 1, "bid", 99.0, 10.0)
    match_trade(ps, {"price": "99.5", "size": "4.0", "is_maker_ask": False}, 0.0)
    assert ps.position == 0.0
    assert ps.orders[1].remaining == 10.0


def test_paper_unrealized_pnl():
    ps = PaperState()
    submit(ps, 1, "bid", 100.0, 2.0)
    match_trade(ps, {"price": "100.0", "size": "2.0", "is_maker_ask": False}, 0.0)
    assert abs(unrealized_pnl(ps, 110.0) - 20.0) < 1e-9
    assert abs(unrealized_pnl(ps, 95.0) - (-10.0)) < 1e-9


def test_paper_fees_charged():
    ps = PaperState(maker_fee_frac=0.0001)  # 1 bps
    submit(ps, 1, "bid", 100.0, 10.0)
    match_trade(ps, {"price": "100.0", "size": "10.0", "is_maker_ask": False}, ps.maker_fee_frac)
    assert ps.fees > 0.0


def test_paper_short_then_cover():
    ps = PaperState()
    submit(ps, 1, "ask", 100.0, 1.0)
    match_trade(ps, {"price": "100.0", "size": "1.0", "is_maker_ask": True}, 0.0)
    assert ps.position == -1.0
    submit(ps, 2, "bid", 98.0, 1.0)
    match_trade(ps, {"price": "98.0", "size": "1.0", "is_maker_ask": False}, 0.0)
    assert ps.position == 0.0
    assert abs(ps.realized_pnl - 2.0) < 1e-9


def _run():
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))


if __name__ == "__main__":
    _run()
