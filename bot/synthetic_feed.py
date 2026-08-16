"""Synthetic market feed for demo sessions when the live WS is unreachable.

Drives a random-walk order book + tape so the full engine (quotes, fills,
metrics, stop-loss) can be exercised without touching Lighter.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from typing import Optional

log = logging.getLogger("xyzd.synthfeed")


class SyntheticFeed:
    """Interface-compatible subset of MarketFeed."""

    def __init__(
        self,
        market_index: int,
        start_price: float = 100.0,
        tick: float = 0.01,
        size_step: float = 0.0001,
        base_half_bps: float = 5.0,
    ):
        self.market_index = market_index
        self.mid = float(start_price)
        self.tick = tick
        self.size_step = size_step
        self.base_half_bps = base_half_bps

        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.trades: deque[dict] = deque(maxlen=4096)
        self.stats: dict = {}
        self.account: dict = {}
        self.account_orders: dict = {}
        self.connected = False
        self.ever_connected = False
        self.book_updated_at = 0.0
        self._closed = False
        self._task: asyncio.Task | None = None
        self._now_ms = int(time.time() * 1000)

    # ── lifecycle ─────────────────────────────────────────────
    async def start(self) -> None:
        self._closed = False
        self.connected = True
        self.ever_connected = True
        self.book_updated_at = time.time()
        self._rebuild_book()
        self.stats = {
            "mark_price": self.mid,
            "index_price": self.mid,
            "mid_price": self.mid,
        }
        self._task = asyncio.create_task(self._loop())
        log.info("synthetic feed started market=%s @ %.2f", self.market_index, self.mid)

    async def stop(self) -> None:
        self._closed = True
        self.connected = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._closed:
            await asyncio.sleep(random.uniform(0.20, 0.35))
            try:
                self._step()
            except Exception as exc:  # noqa: BLE001
                log.warning("synthetic step: %s", exc)

    # ── simulation ────────────────────────────────────────────
    def _step(self) -> None:
        drift = random.gauss(0.0, 0.0004)  # log-return std per step
        self.mid = max(1e-6, self.mid * (1.0 + drift))
        self.mid = round(self.mid, 6)

        self._rebuild_book()
        self.book_updated_at = time.time()

        self.stats = {
            "mark_price": self.mid,
            "index_price": self.mid,
            "mid_price": self.mid,
        }

        if random.random() < 0.85:
            is_buy = random.random() < 0.5
            best_bid = max(self.bids) if self.bids else self.mid
            best_ask = min(self.asks) if self.asks else self.mid
            spread = max(best_ask - best_bid, self.tick)
            if is_buy:
                # taker buy lifts resting asks (is_maker_ask=True)
                price = round(best_ask + random.choice([0, 0, 0, 1, 2, 3]) * spread * 0.25, 6)
                is_maker_ask = True
            else:
                # taker sell hits resting bids (is_maker_ask=False)
                price = round(best_bid - random.choice([0, 0, 0, 1, 2, 3]) * spread * 0.25, 6)
                is_maker_ask = False
            size = round(random.uniform(0.01, 2.0), 6)
            self.trades.append(
                {
                    "trade_id": self._now_ms + random.randint(1, 1000),
                    "market_id": self.market_index,
                    "size": f"{size}",
                    "price": f"{price}",
                    "usd_amount": f"{round(price * size, 2)}",
                    "is_maker_ask": is_maker_ask,
                    "_received_at": time.time(),
                }
            )
            self._now_ms += random.randint(1, 10)

    def _rebuild_book(self) -> None:
        half = self.mid * self.base_half_bps / 1e4
        spread = max(half, self.tick)
        bids: dict[float, float] = {}
        asks: dict[float, float] = {}
        for i in range(1, 6):
            p = self.mid - spread * i
            q = round(max(0.01, self.mid / 100.0 * random.uniform(0.8, 3.0)), 8)
            bids[round(p, 6)] = q
        for i in range(1, 6):
            p = self.mid + spread * i
            q = round(max(0.01, self.mid / 100.0 * random.uniform(0.8, 3.0)), 8)
            asks[round(p, 6)] = q
        self.bids = bids
        self.asks = asks

    # ── MarketFeed-compatible accessors ───────────────────────
    @property
    def best_bid(self) -> Optional[tuple[float, float]]:
        if not self.bids:
            return None
        p = max(self.bids)
        return p, self.bids[p]

    @property
    def best_ask(self) -> Optional[tuple[float, float]]:
        if not self.asks:
            return None
        p = min(self.asks)
        return p, self.asks[p]

    def recent_trades(self, window_s: float) -> list[dict]:
        cutoff = time.time() - window_s
        return [t for t in self.trades if t["_received_at"] >= cutoff]

    def position(self) -> dict | None:
        return None

    def our_fills(self, window_s: float = 3600.0) -> list[dict]:
        return []

    def open_orders(self) -> list[dict]:
        return []
