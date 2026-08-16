# LIGHTEROPS

Autonomous market-making bot for the **Lighter** perpetuals exchange (Robinhood
deployment), modeled on lighter.xyzd.live. Two-sided post-only quoting with an
adaptive spread, inventory-aware skew, microprice fair value, stop-loss and a
stale-feed guard — driven from a browser dashboard.

## Stack

- **Backend** — FastAPI + SQLite (aiosqlite). Wallet (EVM) sign-in → JWT.
  Lighter API keys are stored encrypted (Fernet, derived from `XYZD_SECRET_KEY`).
- **Bot** — async engine per session: WebSocket market feed (book / trades /
  stats / account), order management with pacing + hysteresis, paper simulator
  for demo mode, live order placement via `lighter-sdk`.
- **Frontend** — static landing page + ops dashboard (vanilla JS). Wallet
  sign-in, credential management, session create/start/stop, metrics every 5s.

## Quick start (local)

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env          # then edit XYZD_SECRET_KEY at minimum
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000` → **Open Dashboard** → connect an EVM wallet.

To try it without touching the real exchange, set `XYZD_SYNTHETIC_DEMO=true`
and create sessions in **demo** mode — the engine quotes against a simulated
book and tape. `XYZD_SYNTHETIC_DEMO` is also handy where the Lighter WebSocket
endpoint is geo-blocked (it returns `code 20558 restricted jurisdiction` from
some regions; the REST API is unaffected).

## Deploy (Docker)

```bash
cp .env.example .env          # set a strong XYZD_SECRET_KEY
docker compose up -d --build
```

Data (SQLite) persists in `./data`. Restarting the container auto-resumes
sessions that were `RUNNING`.

### Optional: HTTPS with your own domain

A `Caddyfile` is included for a Caddy reverse-proxy service that provisions a
free Let's Encrypt certificate automatically. It is **not** part of the default
stack — the app binds `8000` directly.

1. Point a DNS `A` record at the server, e.g. `ops.yourdomain.com → <ip>`.
2. Add a `caddy` service to `docker-compose.yml`:
   ```yaml
   caddy:
     image: caddy:2-alpine
     restart: unless-stopped
     ports: ["80:80", "443:443"]
     volumes:
       - ./Caddyfile:/etc/caddy/Caddyfile:ro
       - caddy_data:/data
       - caddy_config:/config
     env_file: [.env]
     depends_on: [lighterops]
   ```
3. Set `XYZD_DOMAIN=ops.yourdomain.com` in `.env`, then `docker compose up -d`.

Your dashboard is then live at `https://ops.yourdomain.com` (cert issued and
renewed automatically). Leave `XYZD_DOMAIN` empty to keep plain
`http://<ip>:8000`. If a Caddy instance is already running on the host (e.g.
proxying other services), add a site block to its config instead:

```
ops.yourdomain.com {
	reverse_proxy 127.0.0.1:8000
}
```

## Configuration

All settings come from environment variables (see `.env.example`):

| Variable | Meaning |
|---|---|
| `XYZD_SECRET_KEY` | Master secret → Fernet key + JWT secret. **Keep secret.** |
| `XYZD_HOST` / `XYZD_PORT` | HTTP bind address / port |
| `XYZD_DOMAIN` | Public domain for Caddy HTTPS (empty = plain http) |
| `XYZD_DB_PATH` | SQLite file path |
| `XYZD_JWT_EXPIRE_HOURS` | Dashboard JWT lifetime |
| `XYZD_LIGHTER_PROFILE` | `mainnet` / `robinhood` / `testnet` / `robinhood_testnet` |
| `XYZD_INTEGRATOR_ACCOUNT_INDEX` | Builder-fee collector account (0 = disabled) |
| `XYZD_INTEGRATOR_MAKER_FEE_TICKS` | Maker fee in 0.01 bps ticks (10 = 0.1 bps) |
| `XYZD_INTEGRATOR_TAKER_FEE_TICKS` | Taker fee in 0.01 bps ticks |
| `XYZD_TRADING_ENABLED` | Master switch for live order placement |
| `XYZD_DEFAULT_ORDER_SIZE` / `MIN_ORDER_SIZE` | Session default / minimum order size (USD) |
| `XYZD_DEFAULT_STOP_LOSS` | Default session stop-loss (USD) |
| `XYZD_TICK_MS` | Engine loop tick (default 250 ms) |
| `XYZD_FAIR_MICROPRICE_WEIGHT` | Microprice vs mid blend for fair value |
| `XYZD_HYSTERESIS_MULT` | Quote-change hysteresis (fraction of half-spread) |
| `XYZD_REQ_VOL_WINDOW_S` / `TOX_WINDOW_S` | Volume / toxicity windows |
| `XYZD_SYNTHETIC_DEMO` | Use the simulated feed for demo sessions |
| `XYZD_SYNTHETIC_START_PRICE` | Starting price for the simulated feed |

## API

All endpoints under `/v1` (see `/docs` when running).

- `POST /v1/auth/nonce` → `{ address }` returns a signable message
- `POST /v1/auth/login` → `{ address, signature }` returns a JWT
- `POST /v1/lighter/credentials` — save + validate API key (auth required)
- `GET /v1/lighter/credentials/status`, `GET /v1/lighter/integrator/status`
- `GET /v1/markets`, `GET /v1/markets/{index}`, `GET /v1/public/config`
- `POST /v1/sessions`, `GET /v1/sessions`, `GET /v1/sessions/{id}`,
  `POST /v1/sessions/{id}/start`, `POST /v1/sessions/{id}/stop`,
  `GET /v1/sessions/{id}/metrics`
- `GET /v1/metrics/overall`

## How the bot quotes

1. Fair value blends top-of-book mid with a depth-weighted **microprice**.
2. Half-spread widens with recent log-return volatility and toxic flow
   (CVD + book imbalance), clamped to a configurable max.
3. Inventory **skew** pushes the quote away from the held position; at the
   hard-limit ratio only reduce-only quotes remain.
4. Quotes are re-placed when the desired price/size drifts past hysteresis;
   order churn is paced and confirms fills via the account stream.
5. Stale feed ⇒ `RISK_PAUSED` (quotes cancelled). Session loss beyond the
   stop-loss ⇒ `LOSS_LIMIT` (quotes cancelled, no position forced).

## Demo vs live

- **demo** — the engine places orders against `bot/paper.py`, which only fills
  when the live tape (or synthetic tape) trades through the resting quote. No
  API key required.
- **live** — real post-only orders via `lighter-sdk`. Needs a saved credential
  and `XYZD_TRADING_ENABLED=true`.

## Tests

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest tests/ -q
```

## Validate before you pay for a VPS

With the server running and `XYZD_SYNTHETIC_DEMO=true` in `.env`, run the
end-to-end demo smoke test — it exercises auth, credential validation, static
pages, live market metadata, and two concurrent demo sessions (ETH/maker,
BTC/guru) with streaming metrics, then reports pass/fail:

```bash
.venv/bin/python scripts/demo_smoke.py            # local
.venv/bin/python scripts/demo_smoke.py http://YOUR_SERVER:8000
```

A session keeps trading across server restarts: the worker suspends cleanly on
shutdown (orders cancelled, status kept `RUNNING`) and restores automatically on
the next boot. Restart the service and watch `/v1/sessions` for the session to
resume quoting.
