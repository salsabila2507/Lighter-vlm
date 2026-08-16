"""Application settings, loaded from environment variables."""
from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _b(v: str, default: bool) -> bool:
    return os.getenv(v, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _f(v: str, default: float) -> float:
    try:
        return float(os.getenv(v, default))
    except (TypeError, ValueError):
        return default


def _i(v: str, default: int) -> int:
    try:
        return int(os.getenv(v, default))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    secret_key: str = field(
        default_factory=lambda: os.getenv("XYZD_SECRET_KEY", "insecure-dev-key")
    )
    host: str = field(default_factory=lambda: os.getenv("XYZD_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _i("XYZD_PORT", 8000))
    db_path: str = field(default_factory=lambda: os.getenv("XYZD_DB_PATH", "data/xyzd.db"))
    jwt_expire_hours: int = field(default_factory=lambda: _i("XYZD_JWT_EXPIRE_HOURS", 24))

    lighter_profile: str = field(
        default_factory=lambda: os.getenv("XYZD_LIGHTER_PROFILE", "robinhood")
    )
    trading_enabled: bool = field(default_factory=lambda: _b("XYZD_TRADING_ENABLED", True))

    integrator_account_index: int = field(
        default_factory=lambda: _i("XYZD_INTEGRATOR_ACCOUNT_INDEX", 0)
    )
    integrator_maker_fee_ticks: int = field(
        default_factory=lambda: _i("XYZD_INTEGRATOR_MAKER_FEE_TICKS", 0)
    )
    integrator_taker_fee_ticks: int = field(
        default_factory=lambda: _i("XYZD_INTEGRATOR_TAKER_FEE_TICKS", 0)
    )

    default_order_size: float = field(default_factory=lambda: _f("XYZD_DEFAULT_ORDER_SIZE", 30.0))
    min_order_size: float = field(default_factory=lambda: _f("XYZD_MIN_ORDER_SIZE", 25.0))
    default_stop_loss: float = field(default_factory=lambda: _f("XYZD_DEFAULT_STOP_LOSS", 5.0))

    tick_ms: int = field(default_factory=lambda: _i("XYZD_TICK_MS", 250))
    fair_microprice_weight: float = field(
        default_factory=lambda: _f("XYZD_FAIR_MICROPRICE_WEIGHT", 0.5)
    )
    hysteresis_mult: float = field(default_factory=lambda: _f("XYZD_HYSTERESIS_MULT", 0.25))
    req_vol_window_s: float = field(default_factory=lambda: _f("XYZD_REQ_VOL_WINDOW_S", 10.0))
    tox_window_s: float = field(default_factory=lambda: _f("XYZD_TOX_WINDOW_S", 10.0))

    # synthetic demo feed (for regions where the Lighter WS is geo-blocked)
    synthetic_demo: bool = field(default_factory=lambda: _b("XYZD_SYNTHETIC_DEMO", False))
    synthetic_start_price: float = field(
        default_factory=lambda: _f("XYZD_SYNTHETIC_START_PRICE", 100.0)
    )

    # walletconnect
    walletconnect_project_id: str = field(
        default_factory=lambda: os.getenv("WALLETCONNECT_PROJECT_ID", "")
    )

    # ── derived ──────────────────────────────────────────────
    def fernet_key(self) -> bytes:
        """32 url-safe base64 bytes for Fernet, derived from SECRET_KEY."""
        digest = hashlib.sha256(self.secret_key.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)

    def jwt_secret(self) -> bytes:
        return hashlib.sha256(self.secret_key.encode("utf-8")).digest()

    def endpoint_profile(self):
        import lighter

        if self.lighter_profile not in lighter.ENDPOINT_PROFILES:
            raise ValueError(
                f"Unknown lighter profile {self.lighter_profile!r}; "
                f"choose from {list(lighter.ENDPOINT_PROFILES)}"
            )
        return lighter.ENDPOINT_PROFILES[self.lighter_profile]


@lru_cache
def get_settings() -> Settings:
    return Settings()
