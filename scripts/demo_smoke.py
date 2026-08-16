#!/usr/bin/env python
"""End-to-end demo-mode smoke test for LIGHTEROPS.

Run against a live server (default http://127.0.0.1:8000). Exercises the whole
stack in demo/synthetic mode so you can validate everything before paying for a
VPS. Exits non-zero if any check fails.

Usage:
    .venv/bin/python scripts/demo_smoke.py [BASE_URL]
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

from eth_account import Account
from eth_account.messages import encode_defunct

BASE = os.environ.get("XYZD_SMOKE_BASE", sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000")

PASS = 0
FAIL = 0


def check(name, ok, extra=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  PASS  {name}{('  — ' + extra) if extra else ''}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}{('  — ' + extra) if extra else ''}")


def post(path, body, token=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def get(path, token=None):
    h = {}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def raw_get(path):
    req = urllib.request.Request(BASE + path)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.headers.get("Content-Type", ""), len(r.read())


def main():
    print(f"\n== LIGHTEROPS demo smoke test @ {BASE} ==\n")
    acct = Account.create()

    # ── static + public ──────────────────────────────────────
    print("1. Static & public endpoints")
    st, ct, _ = raw_get("/")
    check("GET / (landing)", st == 200 and "html" in ct)
    st, ct, _ = raw_get("/ops")
    check("GET /ops (dashboard)", st == 200 and "html" in ct)
    st, _, _ = raw_get("/static/app.js")
    check("GET /static/app.js", st == 200)
    st, _, _ = raw_get("/docs")
    check("GET /docs (OpenAPI)", st == 200)

    cfg = get("/v1/public/config")
    check("GET /v1/public/config", "network" in cfg and "trading_enabled" in cfg)

    markets = get("/v1/markets")
    check("GET /v1/markets", isinstance(markets, list) and len(markets) > 3, f"{len(markets)} markets")
    check("markets have meta", all({"symbol", "market_index", "price_decimals"} <= set(m) for m in markets))
    eth = next((m for m in markets if m["symbol"] == "ETH"), markets[0])
    btc = next((m for m in markets if m["symbol"] == "BTC"), markets[0])

    # ── auth ─────────────────────────────────────────────────
    print("\n2. Wallet auth")
    nonce = post("/v1/auth/nonce", {"address": acct.address})
    check("nonce issued", "message" in nonce and "nonce" in nonce)
    bad = acct.sign_message(encode_defunct(text="wrong message")).signature.hex()
    try:
        post("/v1/auth/login", {"address": acct.address, "signature": "0x" + bad})
        check("login rejects wrong signature", False)
    except urllib.error.HTTPError:
        check("login rejects wrong signature", True)
    sig = acct.sign_message(encode_defunct(text=nonce["message"])).signature.hex()
    tok = post("/v1/auth/login", {"address": acct.address, "signature": "0x" + sig})["token"]
    check("login issues JWT", bool(tok) and tok.count(".") == 2)
    try:
        get("/v1/sessions")
        check("protected route without token rejected", False)
    except urllib.error.HTTPError as e:
        check("protected route without token rejected", e.code == 401)

    # ── credential validation ────────────────────────────────
    print("\n3. Credential validation")
    try:
        post("/v1/lighter/credentials", {"account_index": 1, "api_key_index": 10, "api_private_key": "ab" * 40}, tok)
        check("dummy key rejected by Lighter", False)
    except urllib.error.HTTPError as e:
        check("dummy key rejected by Lighter", e.code == 400)
    try:
        post("/v1/lighter/credentials", {"account_index": 1, "api_key_index": 10, "api_private_key": "0xshort"}, tok)
        check("short key rejected client-side", False)
    except urllib.error.HTTPError as e:
        check("short key rejected client-side", e.code == 400)

    # ── session lifecycle (multi-market, multi-preset) ───────
    print("\n4. Demo sessions")
    sid_eth = post("/v1/sessions", {
        "account_index": 1, "market_index": eth["market_index"], "capital": "2000", "max_position": "1",
        "mode": "demo", "config": {"preset": "maker", "max_notional": "30", "max_session_loss": "5"},
    }, tok)["id"]
    sid_btc = post("/v1/sessions", {
        "account_index": 1, "market_index": btc["market_index"], "capital": "2000", "max_position": "1",
        "mode": "demo", "config": {"preset": "guru", "max_notional": "50", "max_session_loss": "8"},
    }, tok)["id"]
    check("created 2 sessions", bool(sid_eth) and bool(sid_btc))

    post(f"/v1/sessions/{sid_eth}/start", {}, tok)
    post(f"/v1/sessions/{sid_btc}/start", {}, tok)
    check("both started", True)

    # poll for 18s
    seen_ok = {sid_eth: False, sid_btc: False}
    deadline = time.time() + 18
    last = {}
    while time.time() < deadline:
        time.sleep(3)
        for sid in (sid_eth, sid_btc):
            m = get(f"/v1/sessions/{sid}/metrics", tok)
            last[sid] = m
            if m.get("status") == "RUNNING" and (m.get("quotes") or {}).get("bid") and (m.get("quotes") or {}).get("ask"):
                seen_ok[sid] = True
    for label, sid in (("ETH/maker", sid_eth), ("BTC/guru", sid_btc)):
        m = last[sid]
        check(f"{label}: RUNNING + quotes", seen_ok[sid], f"status={m.get('status')} bid={str((m.get('quotes') or {}).get('bid'))[:40]}")

    eth_metrics = last.get(sid_eth, {})
    keys = {"fill_count", "volume", "fees", "realized_pnl", "unrealized_pnl", "net_pnl", "cpm",
            "runtime_seconds", "ws_status", "position", "mark_price", "quotes", "status"}
    check("metrics keys complete", keys <= set(eth_metrics), f"got {len(eth_metrics)} keys")
    check("ws_status connected", eth_metrics.get("ws_status") == "CONNECTED")

    post(f"/v1/sessions/{sid_eth}/stop", {}, tok)
    time.sleep(1)
    e_after = get(f"/v1/sessions/{sid_eth}/metrics", tok)
    check("session 1 stopped cleanly", e_after.get("status") == "STOPPED")
    post(f"/v1/sessions/{sid_btc}/stop", {}, tok)

    sessions = get("/v1/sessions", tok)
    check("session list has both", len(sessions) >= 2)

    overall = get("/v1/metrics/overall", tok)
    check("overall metrics present", "volume" in overall and "assets" in overall)

    # ── unauthorized access to other user's session ──────────
    print("\n5. Isolation")
    other = Account.create()
    n2 = post("/v1/auth/nonce", {"address": other.address})
    sig2 = other.sign_message(encode_defunct(text=n2["message"])).signature.hex()
    tok2 = post("/v1/auth/login", {"address": other.address, "signature": "0x" + sig2})["token"]
    try:
        get(f"/v1/sessions/{sid_eth}/metrics", tok2)
        check("other wallet cannot read session", False)
    except urllib.error.HTTPError as e:
        check("other wallet cannot read session", e.code in (404, 403))

    print(f"\n== RESULT: {PASS} passed, {FAIL} failed ==")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
