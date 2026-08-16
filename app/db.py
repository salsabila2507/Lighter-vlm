"""SQLite persistence (aiosqlite)."""
from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Optional

import aiosqlite
from contextlib import asynccontextmanager

from .config import get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS nonces (
    address    TEXT PRIMARY KEY,
    nonce      TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS credentials (
    owner_address TEXT NOT NULL,
    account_index INTEGER NOT NULL,
    api_key_index INTEGER NOT NULL,
    key_encrypted BLOB NOT NULL,
    created_at    INTEGER NOT NULL,
    PRIMARY KEY (owner_address, account_index)
);
CREATE TABLE IF NOT EXISTS sessions (
    id           TEXT PRIMARY KEY,
    owner_address TEXT NOT NULL,
    account_index INTEGER NOT NULL,
    api_key_index INTEGER NOT NULL,
    market_index  INTEGER NOT NULL,
    symbol       TEXT NOT NULL,
    preset       TEXT NOT NULL,
    mode         TEXT NOT NULL DEFAULT 'live',
    config_json  TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'CREATED',
    error        TEXT,
    created_at   INTEGER NOT NULL,
    started_at   INTEGER,
    stopped_at   INTEGER,
    metrics_json TEXT
);
"""


async def init_db() -> None:
    s = get_settings()
    os.makedirs(os.path.dirname(s.db_path) or ".", exist_ok=True)
    async with aiosqlite.connect(s.db_path) as db:
        await db.executescript(SCHEMA)
        await db.commit()


@asynccontextmanager
async def db_connect():
    """Open a row-factory connection. Usage: `async with db_connect() as db:`."""
    s = get_settings()
    db = aiosqlite.connect(s.db_path)
    async with db as conn:
        conn.row_factory = aiosqlite.Row
        yield conn


# ── nonces ─────────────────────────────────────────────────
async def save_nonce(address: str, nonce: str, expires_at: int) -> None:
    async with db_connect() as db:
        await db.execute(
            "INSERT OR REPLACE INTO nonces(address, nonce, expires_at) VALUES(?,?,?)",
            (address.lower(), nonce, expires_at),
        )
        await db.commit()


async def consume_nonce(address: str, nonce: str) -> bool:
    async with db_connect() as db:
        cur = await db.execute(
            "SELECT nonce, expires_at FROM nonces WHERE address=?", (address.lower(),)
        )
        row = await cur.fetchone()
        if not row or row["nonce"] != nonce or row["expires_at"] < int(time.time()):
            return False
        await db.execute("DELETE FROM nonces WHERE address=?", (address.lower(),))
        await db.commit()
        return True


# ── credentials ────────────────────────────────────────────
async def upsert_credential(owner: str, account_index: int, api_key_index: int, key_encrypted: bytes) -> None:
    async with db_connect() as db:
        await db.execute(
            """INSERT INTO credentials(owner_address, account_index, api_key_index, key_encrypted, created_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(owner_address, account_index) DO UPDATE SET
                 api_key_index=excluded.api_key_index,
                 key_encrypted=excluded.key_encrypted,
                 created_at=excluded.created_at""",
            (owner.lower(), account_index, api_key_index, key_encrypted, int(time.time())),
        )
        await db.commit()


async def get_credential(owner: str, account_index: int) -> Optional[dict]:
    async with db_connect() as db:
        cur = await db.execute(
            "SELECT * FROM credentials WHERE owner_address=? AND account_index=?",
            (owner.lower(), account_index),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def list_credentials(owner: str) -> list[dict]:
    async with db_connect() as db:
        cur = await db.execute(
            "SELECT * FROM credentials WHERE owner_address=? ORDER BY account_index",
            (owner.lower(),),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


# ── sessions ───────────────────────────────────────────────
def new_session_id() -> str:
    return uuid.uuid4().hex


async def create_session(
    owner: str,
    account_index: int,
    api_key_index: int,
    market_index: int,
    symbol: str,
    preset: str,
    mode: str,
    config: dict,
) -> dict:
    sid = new_session_id()
    async with db_connect() as db:
        await db.execute(
            """INSERT INTO sessions(id, owner_address, account_index, api_key_index,
               market_index, symbol, preset, mode, config_json, status, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                sid, owner.lower(), account_index, api_key_index, market_index, symbol,
                preset, mode, json.dumps(config), "CREATED", int(time.time()),
            ),
        )
        await db.commit()
    return {"id": sid}


async def get_session(sid: str) -> Optional[dict]:
    async with db_connect() as db:
        cur = await db.execute("SELECT * FROM sessions WHERE id=?", (sid,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def list_sessions(owner: Optional[str] = None) -> list[dict]:
    async with db_connect() as db:
        if owner:
            cur = await db.execute(
                "SELECT * FROM sessions WHERE owner_address=? ORDER BY created_at DESC",
                (owner.lower(),),
            )
        else:
            cur = await db.execute("SELECT * FROM sessions ORDER BY created_at DESC")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def update_session_status(sid: str, status: str, error: str | None = None, stopped_at: int | None = None) -> None:
    async with db_connect() as db:
        await db.execute(
            "UPDATE sessions SET status=?, error=?, stopped_at=? WHERE id=?",
            (status, error, stopped_at, sid),
        )
        await db.commit()


async def set_session_started(sid: str) -> None:
    async with db_connect() as db:
        await db.execute(
            "UPDATE sessions SET status='RUNNING', started_at=?, stopped_at=NULL, error=NULL WHERE id=?",
            (int(time.time()), sid),
        )
        await db.commit()


async def save_session_metrics(sid: str, metrics: dict) -> None:
    async with db_connect() as db:
        await db.execute(
            "UPDATE sessions SET metrics_json=? WHERE id=?",
            (json.dumps(metrics), sid),
        )
        await db.commit()


def session_metrics(session: dict) -> dict:
    try:
        return json.loads(session.get("metrics_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}


def session_config(session: dict) -> dict:
    try:
        return json.loads(session.get("config_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
