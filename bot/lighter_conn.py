"""Lighter connection management + market metadata cache."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Optional

import lighter

from app.config import get_settings


@dataclass
class MarketMeta:
    symbol: str
    market_index: int
    market_type: str
    price_decimals: int
    size_decimals: int
    min_base_amount: float
    tick_size: float
    size_step: float
    quote_multiplier: int
    initial_margin_fraction: float
    raw: dict = field(default_factory=dict)


class MarketMetaCache:
    """Periodically refreshes order_book_details from the exchange."""

    def __init__(self, profile_name: str, ttl_s: float = 300.0):
        self.profile_name = profile_name
        self.ttl = ttl_s
        self._markets: dict[int, MarketMeta] = {}
        self._updated_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def profile(self):
        return lighter.ENDPOINT_PROFILES[self.profile_name]

    async def _fetch(self) -> dict[int, MarketMeta]:
        api = lighter.ApiClient(lighter.Configuration(host=self.profile.api_url))
        try:
            oa = lighter.OrderApi(api)
            ob = await oa.order_book_details()
            details = ob.order_book_details or []
            out: dict[int, MarketMeta] = {}
            for d in details:
                price_dec = int(d.supported_price_decimals)
                size_dec = int(d.supported_size_decimals)
                mi = int(d.market_id)
                out[mi] = MarketMeta(
                    symbol=str(d.symbol),
                    market_index=mi,
                    market_type=str(d.market_type),
                    price_decimals=price_dec,
                    size_decimals=size_dec,
                    min_base_amount=float(d.min_base_amount or 0),
                    tick_size=10.0 ** (-price_dec),
                    size_step=10.0 ** (-size_dec),
                    quote_multiplier=int(d.quote_multiplier or 1),
                    initial_margin_fraction=float(d.default_initial_margin_fraction or 0) / 10000.0,
                    raw=d.to_dict(),
                )
            return out
        finally:
            await api.close()

    async def ensure(self) -> dict[int, MarketMeta]:
        async with self._lock:
            if self._markets and (time.time() - self._updated_at) < self.ttl:
                return self._markets
            self._markets = await self._fetch()
            self._updated_at = time.time()
            return self._markets

    async def get(self, market_index: int) -> Optional[MarketMeta]:
        markets = await self.ensure()
        return markets.get(market_index)

    async def symbols(self) -> list[dict]:
        markets = await self.ensure()
        return [
            {
                "symbol": m.symbol,
                "market_index": m.market_index,
                "market_type": m.market_type,
                "price_decimals": m.price_decimals,
                "size_decimals": m.size_decimals,
                "tick_size": str(m.tick_size),
                "size_step": str(m.size_step),
                "min_size": f"{m.min_base_amount:.6f}",
            }
            for m in sorted(markets.values(), key=lambda x: x.market_index)
            if m.market_type == "perp"
        ]


# Shared singleton cache.
_meta_cache: Optional[MarketMetaCache] = None


def get_market_cache() -> MarketMetaCache:
    global _meta_cache
    if _meta_cache is None:
        _meta_cache = MarketMetaCache(get_settings().lighter_profile)
    return _meta_cache


class LighterConnection:
    """Thin wrapper around lighter.SignerClient for one account / api key."""

    def __init__(self, account_index: int, api_key_index: int, api_private_key: str):
        self.account_index = account_index
        self.api_key_index = api_key_index
        self.api_private_key = api_private_key
        self.profile = lighter.ENDPOINT_PROFILES[get_settings().lighter_profile]
        self.client: lighter.SignerClient | None = None
        self.settings = get_settings()

    def build(self) -> None:
        self.client = lighter.SignerClient(
            url=self.profile.api_url,
            account_index=self.account_index,
            api_private_keys={self.api_key_index: self.api_private_key},
            chain_id=self.profile.chain_id,
        )

    def validate(self) -> Optional[str]:
        """Check the API key matches Lighter. Returns error string or None."""
        self.build()
        return self.client.check_client()

    @property
    def integrator_params(self) -> dict:
        s = self.settings
        if s.integrator_account_index:
            return {
                "integrator_account_index": s.integrator_account_index,
                "integrator_maker_fee": s.integrator_maker_fee_ticks,
                "integrator_taker_fee": s.integrator_taker_fee_ticks,
            }
        return {}

    async def place_order(
        self,
        market_index: int,
        client_order_index: int,
        base_amount: int,
        price: int,
        is_ask: bool,
        reduce_only: bool = False,
    ):
        """Post-only limit order (price-time priority, maker only)."""
        assert self.client is not None
        params = self.integrator_params
        return await self.client.create_order(
            market_index=market_index,
            client_order_index=client_order_index,
            base_amount=base_amount,
            price=price,
            is_ask=is_ask,
            order_type=self.client.ORDER_TYPE_LIMIT,
            time_in_force=self.client.ORDER_TIME_IN_FORCE_POST_ONLY,
            reduce_only=reduce_only,
            api_key_index=self.api_key_index,
            **params,
        )

    async def amend_order(
        self,
        market_index: int,
        client_order_index: int,
        base_amount: int,
        price: int,
        is_ask: bool,
        reduce_only: bool = False,
    ):
        assert self.client is not None
        params = self.integrator_params
        return await self.client.modify_order(
            market_index=market_index,
            order_index=client_order_index,
            base_amount=base_amount,
            price=price,
            reduce_only=reduce_only,
            api_key_index=self.api_key_index,
            **params,
        )

    async def cancel_order(self, market_index: int, client_order_index: int):
        assert self.client is not None
        return await self.client.cancel_order(
            market_index=market_index,
            order_index=client_order_index,
            api_key_index=self.api_key_index,
        )

    async def cancel_all(self, market_index: int | None = None):
        """Cancel all GTT orders for this account (optionally one market)."""
        assert self.client is not None
        ts_ms = int(time.time() * 1000)
        return await self.client.cancel_all_orders(
            time_in_force=self.client.ORDER_TIME_IN_FORCE_GOOD_TILL_TIME,
            timestamp_ms=ts_ms,
            cancel_all_market_index=market_index if market_index is not None else 255,
            api_key_index=self.api_key_index,
        )

    async def auth_token(self, deadline_s: int = 7 * 3600) -> str:
        assert self.client is not None
        token, err = self.client.create_auth_token_with_expiry(
            deadline=deadline_s, api_key_index=self.api_key_index
        )
        if err:
            raise RuntimeError(f"auth token error: {err}")
        return token

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()
            self.client = None


async def validate_credential(account_index: int, api_key_index: int, api_private_key: str) -> Optional[str]:
    conn = LighterConnection(account_index, api_key_index, api_private_key)
    try:
        return conn.validate()
    finally:
        await conn.close()


async def resolve_accounts(owner_address: str, keys_by_account: dict[int, dict]) -> list[dict]:
    """Return account list enriched with has_credential / approved for the owner."""
    out = []
    for account_index, cred in sorted(keys_by_account.items()):
        out.append(
            {
                "account_index": account_index,
                "api_key_index": cred["api_key_index"],
                "source": "api_key",
                "has_credential": True,
            }
        )
    return out
