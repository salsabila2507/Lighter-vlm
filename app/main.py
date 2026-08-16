"""FastAPI app entrypoint."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import db
from .config import get_settings
from .worker import get_worker
from .routers import auth as auth_router
from .routers import credentials as cred_router
from .routers import markets as market_router
from .routers import metrics as metrics_router
from .routers import sessions as sessions_router

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("websockets").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_db()
    worker = get_worker()
    await worker.startup()
    yield
    await worker.shutdown()


app = FastAPI(title="Lighter MM Ops", lifespan=lifespan)

app.include_router(auth_router.router)
app.include_router(cred_router.router)
app.include_router(market_router.router)
app.include_router(sessions_router.router)
app.include_router(metrics_router.router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def landing():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/ops", include_in_schema=False)
async def ops():
    return FileResponse(STATIC_DIR / "ops.html")
