"""Realtime WebSocket market-data feed for one market + one account.

Subscribes to:
  order_book/{market}          full depth (batched ~50ms)
  trade/{market}               prints
  market_stats/{market}        index/mark/mid/funding
  account_all/{account}        positions, trades, assets
  account_all_orders/{account} live order state (auth token)

Reconnects automatically with backoff, re-subscribes, and keeps state.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Optional

import websockets

log = logging.getLogger("xyzd.feed")


class MarketFeed:
    def __init__(
        self,
        ws_url: str,
        market_index: int,
        account_index: int | None = None,
        auth_token: str | None = None,
    ):
        self.ws_url = ws_url
        self.market_index = market_index
        self.account_index = account_index
        self.auth_token = auth_token

        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.book_nonce = 0
        self.book_updated_at = 0.0
        self.trades: deque[dict] = deque(maxlen=4096)
        self.stats: dict = {}
        self.account: dict = {}
        self.account_orders: dict = {}
        self.connected = False
        self.ever_connected = False
        self.closed = False

        self._ws: websockets.WebSocketClientProtocol | None = None
        self._task: asyncio.Task | None = None

    # ── lifecycle ─────────────────────────────────────────────
    async def start(self) -> None:
        self.closed = False
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self.closed = True
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _run(self) -> None:
        backoff = 0.5
        while not self.closed:
            try:
                await self._connect_loop()
                backoff = 0.5
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("feed error (market %s): %s", self.market_index, exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 15.0)

    async def _connect_loop(self) -> None:
        while not self.closed:
            try:
                async with websockets.connect(
                    self.ws_url,
                    ping_interval=30,
                    ping_timeout=20,
                    max_queue=4096,
                    compression=None,
                ) as ws:
                    self._ws = ws
                    self.connected = True
                    self.ever_connected = True
                    log.info(
                        "feed connected market=%s account=%s",
                        self.market_index,
                        self.account_index,
                    )
                    await self._reader(ws)
            except (websockets.ConnectionClosed, OSError) as exc:
                if self.closed:
                    return
                log.warning("feed disconnected: %s (reconnect in 1s)", exc)
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if self.closed:
                    return
                log.warning("feed connect error: %s (reconnect in 1s)", exc)
                await asyncio.sleep(1.0)
            finally:
                self.connected = False

    async def _reader(self, ws) -> None:
        keepalive = asyncio.create_task(self._keepalive(ws))
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    continue
                await self._on_message(ws, msg)
        finally:
            keepalive.cancel()

    async def _keepalive(self, ws) -> None:
        try:
            while True:
                await asyncio.sleep(60)
                try:
                    await ws.send(json.dumps({"type": "ping"}))
                except Exception:
                    return
        except asyncio.CancelledError:
            pass

    # ── subscribe ─────────────────────────────────────────────
    async def _subscribe_all(self, ws) -> None:
        subs = [
            ("order_book", f"order_book/{self.market_index}"),
            ("trade", f"trade/{self.market_index}"),
            ("market_stats", f"market_stats/{self.market_index}"),
        ]
        if self.account_index is not None:
            subs.append(("account_all", f"account_all/{self.account_index}"))
        for _kind, channel in subs:
            await ws.send(json.dumps({"type": "subscribe", "channel": channel}))

        # orders channel needs auth token
        if self.account_index is not None and self.auth_token:
            await ws.send(
                json.dumps(
                    {
                        "type": "subscribe",
                        "channel": f"account_all_orders/{self.account_index}",
                        "auth": self.auth_token,
                    }
                )
            )

    # ── message routing ───────────────────────────────────────
    async def _on_message(self, ws, msg: dict) -> None:
        mtype = msg.get("type", "")
        if mtype == "connected":
            await self._subscribe_all(ws)
        elif mtype == "ping":
            try:
                await ws.send(json.dumps({"type": "pong"}))
            except Exception:
                pass
        elif mtype in ("subscribed/order_book", "update/order_book"):
            self._apply_book(msg.get("order_book") or {})
        elif mtype == "update/trade":
            self._apply_trades(msg.get("trades") or [], msg.get("liquidation_trades") or [])
        elif mtype in ("subscribed/market_stats", "update/market_stats"):
            if msg.get("market_stats"):
                self.stats = msg["market_stats"]
        elif mtype in ("subscribed/account_all", "update/account_all"):
            self.account = msg
        elif mtype in ("subscribed/account_all_orders", "update/account_all_orders"):
            orders_by_market = msg.get("orders") or {}
            if self.market_index in orders_by_market:
                self.account_orders[self.market_index] = orders_by_market[self.market_index]
            else:
                # server keeps only touched markets; keep prior state for our market
                pass
        # ignore anything else

    # ── state updates ─────────────────────────────────────────
    def _apply_book(self, ob: dict) -> None:
        if not ob:
            return
        asks = ob.get("asks") or []
        bids = ob.get("bids") or []
        if asks:
            for lvl in asks:
                self.asks[float(lvl["price"])] = float(lvl["size"])
            self.asks = {p: s for p, s in self.asks.items() if s > 0}
        if bids:
            for lvl in bids:
                self.bids[float(lvl["price"])] = float(lvl["size"])
            self.bids = {p: s for p, s in self.bids.items() if s > 0}
        self.book_nonce = ob.get("nonce", self.book_nonce)
        self.book_updated_at = time.time()

    def _apply_trades(self, trades: list, liquidations: list) -> None:
        now = time.time()
        for t in list(trades) + list(liquidations):
            t = dict(t)
            t["_received_at"] = now
            self.trades.append(t)

    # ── helpers ───────────────────────────────────────────────
    @property
    def best_bid(self) -> tuple[float, float] | None:
        if not self.bids:
            return None
        p = max(self.bids)
        return p, self.bids[p]

    @property
    def best_ask(self) -> tuple[float, float] | None:
        if not self.asks:
            return None
        p = min(self.asks)
        return p, self.asks[p]

    def top_n(self, n: int, side: str) -> list[tuple[float, float]]:
        src = self.bids if side == "bid" else self.asks
        key = (lambda p: -p) if side == "bid" else (lambda p: p)
        return [(p, src[p]) for p in sorted(src, key=key)[:n]]

    def recent_trades(self, window_s: float) -> list[dict]:
        cutoff = time.time() - window_s
        return [t for t in self.trades if t["_received_at"] >= cutoff]

    def position(self) -> dict | None:
        if not self.account:
            return None
        positions = self.account.get("positions") or {}
        return positions.get(str(self.market_index))

    def our_fills(self, window_s: float = 3600.0) -> list[dict]:
        if not self.account:
            return []
        trades_by_market = self.account.get("trades") or {}
        trades = trades_by_market.get(str(self.market_index)) or []
        out = []
        for t in trades:
            t = dict(t)
            t["_received_at"] = time.time()
            out.append(t)
        return out

    def open_orders(self) -> list[dict]:
        return list((self.account_orders.get(self.market_index) or []))
