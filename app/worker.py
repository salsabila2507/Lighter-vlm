"""Session worker manager: starts/stops SessionEngine tasks, restores on boot."""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from . import db as dbmod
from .security import decrypt_key
from bot.engine import SessionEngine
from bot.lighter_conn import get_market_cache

log = logging.getLogger("xyzd.worker")


class SessionWorker:
    def __init__(self) -> None:
        self.engines: dict[str, SessionEngine] = {}
        self._startup_done = False

    async def startup(self) -> None:
        """Re-run sessions that were RUNNING before restart."""
        if self._startup_done:
            return
        self._startup_done = True
        rows = await dbmod.list_sessions()
        for row in rows:
            if row["status"] in ("RUNNING", "STARTING"):
                log.info("restoring session %s", row["id"])
                try:
                    await self.launch_session(row)
                except Exception as exc:  # noqa: BLE001
                    log.warning("restore session %s failed: %s", row["id"], exc)
                    await dbmod.update_session_status(row["id"], "ERROR", error=str(exc))

    def get(self, sid: str) -> Optional[SessionEngine]:
        return self.engines.get(sid)

    async def launch_session(self, session: dict) -> SessionEngine:
        existing = self.engines.get(session["id"])
        if existing is not None:
            return existing

        owner = session["owner_address"]
        is_live = session.get("mode") in ("live", "LIVE")
        api_key = ""
        api_key_index = int(session["api_key_index"])
        if is_live:
            cred = await dbmod.get_credential(owner, int(session["account_index"]))
            if cred is None:
                raise RuntimeError("no Lighter API credential connected for this account")
            api_key = decrypt_key(cred["key_encrypted"])
            api_key_index = int(cred["api_key_index"])

        meta = await get_market_cache().get(int(session["market_index"]))
        if meta is None:
            raise RuntimeError(f"unknown market index {session['market_index']}")

        engine = SessionEngine(
            session,
            api_private_key=api_key,
            meta=meta,
            integrator_fee_ticks=engine_integrator_fee_ticks(),
        )
        engine.api_key_index = api_key_index
        self.engines[session["id"]] = engine
        await engine.start()
        return engine

    async def stop_session(self, sid: str, reason: str = "manual") -> None:
        engine = self.engines.pop(sid, None)
        if engine is not None:
            await engine.stop(reason)

    async def shutdown(self) -> None:
        """Stop engines but keep sessions marked RUNNING so they are restored
        on next boot (process shutdown / container restart)."""
        engines = list(self.engines.values())
        self.engines.clear()
        for engine in engines:
            try:
                await engine.stop("shutdown", suspend=True)
            except Exception as exc:  # noqa: BLE001
                log.warning("shutdown session %s: %s", engine.sid, exc)


_worker: Optional[SessionWorker] = None


def get_worker() -> SessionWorker:
    global _worker
    if _worker is None:
        _worker = SessionWorker()
    return _worker


def engine_integrator_fee_ticks() -> int:
    from app.config import get_settings

    return get_settings().integrator_maker_fee_ticks
