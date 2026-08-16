"""Market-making engine: one per session."""
from __future__ import annotations

import asyncio
import logging
import random
import secrets
import time
from collections import deque
from typing import Optional

from app import db as dbmod
from app.config import get_settings
from .lighter_conn import LighterConnection, MarketMeta
from .market_feed import MarketFeed
from .paper import PaperState, cancel as paper_cancel, match_trade as paper_match, submit as paper_submit, unrealized_pnl as paper_upnl
from .presets import preset_params
from .strategy import MarketState, QuoteSpec, compute_quotes

log = logging.getLogger("xyzd.engine")


class SessionEngine:
    def __init__(
        self,
        session: dict,
        api_private_key: str,
        meta: MarketMeta,
        integrator_fee_ticks: int = 0,
    ):
        self.session = session
        self.sid = session["id"]
        self.api_private_key = api_private_key
        self.meta = meta
        self.settings = get_settings()
        self.config = dbmod.session_config(session)
        self.mode = session.get("mode") or "live"
        self.preset_name = session.get("preset") or "maker"
        self.params = preset_params(self.preset_name, self.settings.fair_microprice_weight)
        self.integrator_fee_ticks = integrator_fee_ticks

        self.account_index = int(session["account_index"])
        self.api_key_index = int(session["api_key_index"])
        self.market_index = int(session["market_index"])
        self.max_notional = float(self.config.get("max_notional") or self.settings.default_order_size)
        self.max_session_loss = float(self.config.get("max_session_loss") or self.settings.default_stop_loss)

        self.mid_history: deque[float] = deque(maxlen=256)
        self.mid_ts: deque[float] = deque(maxlen=256)
        self.trades_window: deque[dict] = deque(maxlen=2048)

        # per-side order bookkeeping
        self.sides = {
            "bid": None,
            "ask": None,
        }  # value: dict(cidx, price, size, reduce_only, sent_ts, pending)

        self.conn: LighterConnection | None = None
        self.feed: MarketFeed | None = None
        self.paper: PaperState | None = None

        self.quotes = {"bid": None, "ask": None}
        self.metrics = {}
        self.status = "CREATED"
        self.error: Optional[str] = None
        self.started_at = 0.0
        self._task: asyncio.Task | None = None
        self._stop_flag = False
        self._suspend = False
        self._last_metrics_save = 0.0
        self._base_cidx = secrets.randbits(40)

    # ── lifecycle ─────────────────────────────────────────────
    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop_flag = False
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        self.started_at = time.time()
        await dbmod.set_session_started(self.sid)
        self.status = "STARTING"
        try:
            await self._bootstrap()
            await self._loop()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("session %s engine error", self.sid)
            self.status = "ERROR"
            self.error = str(exc)
            await dbmod.update_session_status(self.sid, "ERROR", error=str(exc), stopped_at=int(time.time()))
        finally:
            await self._cleanup()

    async def _bootstrap(self) -> None:
        if self.mode == "live":
            self.conn = LighterConnection(self.account_index, self.api_key_index, self.api_private_key)
            self.conn.build()
            if self.settings.trading_enabled is False:
                raise RuntimeError("trading disabled by configuration (XYZD_TRADING_ENABLED=false)")
            token = await self.conn.auth_token(7 * 3600)
            self.feed = MarketFeed(
                ws_url=self.conn.profile.ws_url,
                market_index=self.market_index,
                account_index=self.account_index,
                auth_token=token,
            )
            # clear any leftover orders on this market before we start quoting
            try:
                await self.conn.cancel_all(self.market_index)
            except Exception as exc:  # noqa: BLE001
                log.warning("startup cancel_all failed: %s", exc)
        else:
            self.paper = PaperState(initial_collateral=max(500.0, self.max_notional * 2))
            self.paper.maker_fee_frac = self.integrator_fee_ticks / 1e6
            if self.settings.synthetic_demo:
                from .synthetic_feed import SyntheticFeed

                self.feed = SyntheticFeed(
                    market_index=self.market_index,
                    start_price=self.settings.synthetic_start_price,
                    tick=self.meta.tick_size,
                    size_step=self.meta.size_step,
                )
            else:
                self.feed = MarketFeed(
                    ws_url=self._ws_url(),
                    market_index=self.market_index,
                )

        await self.feed.start()
        await self._wait_for_data()

    def _ws_url(self) -> str:
        import lighter

        return lighter.ENDPOINT_PROFILES[self.settings.lighter_profile].ws_url

    async def _wait_for_data(self) -> None:
        deadline = time.time() + 20.0
        while time.time() < deadline:
            if self.feed is None:
                return
            has_book = self.feed.best_bid is not None and self.feed.best_ask is not None
            has_account = self.mode != "live" or bool(self.feed.account)
            if has_book and has_account:
                self.status = "RUNNING"
                await dbmod.update_session_status(self.sid, "RUNNING")
                return
            await asyncio.sleep(0.25)
        raise TimeoutError("market data did not become ready within 20s")

    # ── main loop ─────────────────────────────────────────────
    async def _loop(self) -> None:
        tick = self.settings.tick_ms / 1000.0
        next_metrics = time.time() + 2.0
        while not self._stop_flag:
            started = time.time()
            await self._tick()
            if time.time() >= next_metrics:
                await self._save_metrics()
                next_metrics = time.time() + 2.0
            await asyncio.sleep(max(0.0, tick - (time.time() - started)))

    async def _tick(self) -> None:
        feed = self.feed
        if feed is None:
            return

        # maintain price history + trade window
        mid = None
        bb = feed.best_bid
        ba = feed.best_ask
        if bb and ba:
            mid = (bb[0] + ba[0]) / 2.0
            now = time.time()
            if self.mid_ts and now - self.mid_ts[-1] >= 0.05:
                self.mid_history.append(mid)
                self.mid_ts.append(now)

        self._ingest_trades(feed)

        stale = self._feed_stale(feed)
        if stale:
            self._set_status("RISK_PAUSED")
        elif self.status in ("RISK_PAUSED", "STARTING"):
            self._set_status("RUNNING")

        pos = self._position()
        mark = self._mark_price(mid)

        if not stale and mid is not None and bb is not None and ba is not None:
            spec = compute_quotes(
                self.params,
                MarketState(
                    mid_samples=list(self.mid_history),
                    trades=list(self.trades_window),
                    best_bid=bb[0],
                    best_bid_size=bb[1],
                    best_ask=ba[0],
                    best_ask_size=ba[1],
                    bid_size_at_best=feed.bids.get(bb[0], 0.0),
                    ask_size_at_best=feed.asks.get(ba[0], 0.0),
                    position_base=pos,
                ),
                tick=self.meta.tick_size,
                size_step=self.meta.size_step,
                min_base=self.meta.min_base_amount,
                price_decimals=self.meta.price_decimals,
                mid=mid,
                max_notional=self.max_notional,
            )
            await self._manage_orders(spec)
        else:
            # no usable market: cancel quotes and wait
            await self._cancel_all_quotes()

        await self._update_metrics(mark)

        # stop-loss
        if self._session_pnl() <= -self.max_session_loss:
            log.info("session %s hit stop-loss (%.2f)", self.sid, self._session_pnl())
            self.status = "LOSS_LIMIT"
            await self._cancel_all_quotes()
            self._stop_flag = True
            await dbmod.update_session_status(self.sid, "LOSS_LIMIT", stopped_at=int(time.time()))

    def _feed_stale(self, feed: MarketFeed) -> bool:
        if not feed.ever_connected:
            return True
        if not feed.connected:
            return time.time() - feed.book_updated_at > 3.0
        return time.time() - feed.book_updated_at > 5.0

    def _ingest_trades(self, feed: MarketFeed) -> None:
        now = time.time()
        cutoff = now - max(self.settings.tox_window_s, self.settings.req_vol_window_s) - 5.0
        for t in feed.recent_trades(max(self.settings.tox_window_s, self.settings.req_vol_window_s) + 5.0):
            if t["_received_at"] > cutoff:
                self.trades_window.append(t)
        while self.trades_window and self.trades_window[0]["_received_at"] < cutoff:
            self.trades_window.popleft()

        if self.paper is not None:
            for t in feed.recent_trades(self.settings.tox_window_s + 5.0):
                paper_match(self.paper, t, self.paper.maker_fee_frac)

    # ── order management ──────────────────────────────────────
    def _desired(self, spec: QuoteSpec, side: str):
        if side == "bid":
            if spec.bid_price is None or spec.bid_size is None:
                return None
            return {"price": spec.bid_price, "size": spec.bid_size, "reduce_only": spec.bid_reduce_only}
        if spec.ask_price is None or spec.ask_size is None:
            return None
        return {"price": spec.ask_price, "size": spec.ask_size, "reduce_only": spec.ask_reduce_only}

    async def _manage_orders(self, spec: QuoteSpec) -> None:
        for side in ("bid", "ask"):
            desired = self._desired(spec, side)
            cur = self.sides[side]
            if desired is None:
                if cur is not None:
                    await self._cancel(side)
                continue
            if cur is None:
                await self._place(side, desired)
                continue
            # existing order: is it still alive?
            alive = await self._order_alive(cur)
            if not alive:
                self.sides[side] = None
                await self._place(side, desired)
                continue
            if self._pace_pending(cur):
                continue
            if self._changed(cur, desired, spec.half_spread):
                await self._amend(side, desired)

    def _pace_pending(self, cur: dict) -> bool:
        return time.time() - cur["sent_ts"] < 0.4

    async def _order_alive(self, cur: dict) -> bool:
        if self.paper is not None:
            return cur["cidx"] in self.paper.orders
        feed = self.feed
        if feed is None:
            return False
        # grace period: trust a fresh order even before feed catches up
        if time.time() - cur["sent_ts"] < 1.2:
            return True
        for o in feed.open_orders():
            try:
                if int(o.get("client_order_index") or o.get("client_order_id") or -1) == cur["cidx"]:
                    status = o.get("status", "")
                    if status.startswith("canceled") or status == "filled":
                        return False
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def _changed(self, cur: dict, desired: dict, half_spread: float) -> bool:
        price_drift = abs(desired["price"] - cur["price"])
        threshold = max(self.meta.tick_size, self.settings.hysteresis_mult * half_spread)
        size_drift = abs(desired["size"] - cur["size"]) / max(cur["size"], 1e-12)
        ro_changed = bool(desired["reduce_only"]) != bool(cur["reduce_only"])
        return price_drift >= threshold or size_drift > 0.05 or ro_changed

    def _next_cidx(self, side: str) -> int:
        return self._base_cidx + (1 if side == "ask" else 0)

    async def _place(self, side: str, desired: dict) -> None:
        cidx = self._next_cidx(side)
        if self.paper is not None:
            paper_submit(self.paper, cidx, side, desired["price"], desired["size"])
        else:
            try:
                _, resp, err = await self.conn.place_order(
                    market_index=self.market_index,
                    client_order_index=cidx,
                    base_amount=int(round(desired["size"] * 10 ** self.meta.size_decimals)),
                    price=int(round(desired["price"] * 10 ** self.meta.price_decimals)),
                    is_ask=(side == "ask"),
                    reduce_only=desired["reduce_only"],
                )
                if err:
                    log.warning("place %s failed: %s", side, err)
                    return
            except Exception as exc:  # noqa: BLE001
                log.warning("place %s exception: %s", side, exc)
                return
        self.sides[side] = {**desired, "cidx": cidx, "sent_ts": time.time()}
        self.quotes[side] = {**desired}

    async def _amend(self, side: str, desired: dict) -> None:
        cur = self.sides[side]
        cidx = cur["cidx"]
        if self.paper is not None:
            paper_cancel(self.paper, cidx)
            paper_submit(self.paper, cidx, side, desired["price"], desired["size"])
        else:
            try:
                _, resp, err = await self.conn.amend_order(
                    market_index=self.market_index,
                    client_order_index=cidx,
                    base_amount=int(round(desired["size"] * 10 ** self.meta.size_decimals)),
                    price=int(round(desired["price"] * 10 ** self.meta.price_decimals)),
                    is_ask=(side == "ask"),
                    reduce_only=desired["reduce_only"],
                )
                if err:
                    log.warning("amend %s failed: %s", side, err)
                    return
            except Exception as exc:  # noqa: BLE001
                log.warning("amend %s exception: %s", side, exc)
                return
        self.sides[side] = {**desired, "cidx": cidx, "sent_ts": time.time()}
        self.quotes[side] = {**desired}

    async def _cancel(self, side: str) -> None:
        cur = self.sides[side]
        if cur is None:
            return
        if self.paper is not None:
            paper_cancel(self.paper, cur["cidx"])
        else:
            try:
                await self.conn.cancel_order(self.market_index, cur["cidx"])
            except Exception as exc:  # noqa: BLE001
                log.warning("cancel %s exception: %s", side, exc)
        self.sides[side] = None
        self.quotes[side] = None

    async def _cancel_all_quotes(self) -> None:
        for side in list(self.sides):
            await self._cancel(side)

    # ── position / pnl ────────────────────────────────────────
    def _position(self) -> float:
        if self.paper is not None:
            return self.paper.position
        pos = self.feed.position() if self.feed else None
        if not pos:
            return 0.0
        return float(pos.get("position") or 0.0) * (1.0 if int(pos.get("sign") or 1) >= 0 else -1.0)

    def _mark_price(self, mid: float | None) -> float:
        if self.feed and self.feed.stats:
            try:
                return float(self.feed.stats.get("mark_price") or self.feed.stats.get("index_price") or mid)
            except (TypeError, ValueError):
                pass
        return mid or 0.0

    def _session_pnl(self) -> float:
        m = self.metrics
        return float(m.get("realized_pnl") or 0.0) + float(m.get("unrealized_pnl") or 0.0)

    # ── metrics ───────────────────────────────────────────────
    async def _update_metrics(self, mark: float) -> None:
        feed = self.feed
        if feed is None:
            return
        if self.paper is not None:
            fills = self.paper.fills
            fill_count = len(fills)
            volume = self.paper.volume
            fees = self.paper.fees
            realized = self.paper.realized_pnl
            unrealized = paper_upnl(self.paper, mark)
        else:
            fills = feed.our_fills()
            fill_count = len(fills)
            volume = sum(float(f.get("usd_amount") or 0) for f in fills)
            fees = 0.0
            for f in fills:
                try:
                    fees += float(f.get("maker_fee") or 0) / 1e6 if bool(f.get("is_maker_ask") is not None and f.get("maker_fee")) else 0.0
                    fees += float(f.get("taker_fee") or 0) / 1e6
                except (TypeError, ValueError):
                    pass
            pos = feed.position() if feed else None
            realized = float((pos or {}).get("realized_pnl") or 0.0)
            unrealized = float((pos or {}).get("unrealized_pnl") or 0.0)

        cpm = (fees / volume * 1e6) if volume > 0 else 0.0
        self.metrics = {
            "status": self.status,
            "symbol": self.session.get("symbol"),
            "preset": self.preset_name,
            "fill_count": fill_count,
            "volume": volume,
            "fees": fees,
            "realized_pnl": realized,
            "unrealized_pnl": unrealized,
            "net_pnl": realized + unrealized,
            "cpm": cpm,
            "runtime_seconds": int(time.time() - self.started_at),
            "ws_status": "CONNECTED" if (feed and feed.connected) else "DISCONNECTED",
            "account_synced": bool(feed and feed.account),
            "quotes": {
                "bid": self.quotes["bid"],
                "ask": self.quotes["ask"],
            },
            "mark_price": mark,
            "position": self._position(),
            "updated_at": int(time.time() * 1000),
        }

    async def _save_metrics(self) -> None:
        if self.metrics:
            self.metrics["status"] = self.status
            await dbmod.save_session_metrics(self.sid, self.metrics)

    def _set_status(self, status: str) -> None:
        self.status = status
        if self.metrics:
            self.metrics["status"] = status

    # ── stop / cleanup ────────────────────────────────────────
    async def stop(self, reason: str = "manual", suspend: bool = False) -> None:
        """Stop the engine. With suspend=True the session keeps its RUNNING
        status so the worker restores it on next boot (process shutdown)."""
        if self._stop_flag:
            return
        log.info("stopping session %s (%s%s)", self.sid, reason, " [suspend]" if suspend else "")
        self._stop_flag = True
        self._suspend = suspend
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        if not suspend:
            if self.status not in ("LOSS_LIMIT", "ERROR"):
                self.status = "STOPPED"
                await dbmod.update_session_status(self.sid, "STOPPED", stopped_at=int(time.time()))
        await self._cleanup()

    async def _cleanup(self) -> None:
        if self.mode == "live" and self.conn is not None:
            try:
                await self.conn.cancel_all(self.market_index)
            except Exception as exc:  # noqa: BLE001
                log.warning("cleanup cancel_all failed: %s", exc)
        if self.feed is not None:
            await self.feed.stop()
        if self.conn is not None:
            try:
                await self.conn.close()
            except Exception:  # noqa: BLE001
                pass
        if not self._suspend and self.status in ("STARTING", "RUNNING"):
            self.status = "STOPPED"
        await self._save_metrics()
