"""HeatSetu FastAPI entry point.

Routes and lifecycle stay here; validation, SQLite storage/alert transitions and
Telegram live in ``heatsetu_server`` modules. This keeps hardware/server changes
local while retaining a one-command deployment: ``uvicorn app:app``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from heatsetu_server import config, notifications, storage
from heatsetu_server.models import CommandIn, ReadingIn

# Mutable aliases are intentional: tests and a one-off embedded deployment can
# override them without editing internal modules.
BASE_DIR = config.BASE_DIR
API_KEY = config.API_KEY
ADMIN_TOKEN = config.ADMIN_TOKEN
TELEGRAM_BOT_TOKEN = config.TELEGRAM_BOT_TOKEN
TELEGRAM_CHAT_ID = config.TELEGRAM_CHAT_ID
DB_PATH: Path = config.DB_PATH
OFFLINE_AFTER_SECONDS = config.OFFLINE_AFTER_SECONDS

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("heatsetu")

# Compatibility aliases for diagnostics/tests from the first prototype.
_telegram_last_sent = notifications.last_sent


# ---------------------------- storage wrappers ------------------------------
# These preserve convenient public helpers while all implementation stays in
# storage.py. They always use the current DB_PATH alias.
def utc_iso(timestamp: float) -> str:
    return storage.utc_iso(timestamp)


def db_connect() -> sqlite3.Connection:
    return storage.connect(DB_PATH)


def init_db() -> None:
    storage.init_db(DB_PATH)


def cleanup_old_readings(db: sqlite3.Connection, now: float) -> None:
    storage.cleanup_old_readings(db, now)


def add_alert(db: sqlite3.Connection, **kwargs: Any) -> dict[str, Any]:
    return storage.add_alert(db, **kwargs)


def risk_transition_alert(db: sqlite3.Connection, **kwargs: Any) -> dict[str, Any] | None:
    return storage.risk_transition_alert(db, **kwargs)


def store_reading(reading: ReadingIn) -> tuple[int, list[dict[str, Any]]]:
    return storage.store_reading(DB_PATH, reading)


def row_to_reading(row: sqlite3.Row) -> dict[str, Any]:
    return storage.row_to_reading(row)


def row_to_command(row: sqlite3.Row) -> dict[str, Any]:
    return storage.row_to_command(row)


def get_status_data() -> dict[str, Any]:
    return storage.status_data(DB_PATH)


def mark_stale_devices_offline() -> None:
    storage.mark_stale_devices_offline(DB_PATH)


# ---------------------------- auth / optional Telegram ----------------------
def require_device_key(
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    if x_api_key is None or not secrets.compare_digest(x_api_key, API_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


def require_admin_token(
    x_admin_token: Annotated[str | None, Header(alias="X-Admin-Token")] = None,
) -> None:
    if x_admin_token is None or not secrets.compare_digest(x_admin_token, ADMIN_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Admin-Token")


def telegram_message(notification: dict[str, Any]) -> str:
    return notifications.message_for(notification)


async def send_telegram_notification(notification: dict[str, Any]) -> None:
    await notifications.send(
        notification, bot_token=TELEGRAM_BOT_TOKEN, chat_id=TELEGRAM_CHAT_ID,
    )


async def offline_monitor() -> None:
    while True:
        try:
            await asyncio.sleep(5)
            await asyncio.to_thread(mark_stale_devices_offline)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Offline monitor failed; it will retry")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    monitor_task = asyncio.create_task(offline_monitor())
    try:
        yield
    finally:
        monitor_task.cancel()
        try:
            await monitor_task
        except asyncio.CancelledError:
            pass


# Disable FastAPI's Swagger/ReDoc pages because their default HTML references
# CDN assets. The dashboard and every required endpoint remain fully local.
app = FastAPI(
    title="HeatSetu", version="1.0.0", lifespan=lifespan,
    docs_url=None, redoc_url=None,
)
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------------------- dashboard / health ----------------------------
@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "HeatSetu", "time": utc_iso(time.time())}


# ---------------------------- device + dashboard API ------------------------
@app.post("/api/readings", dependencies=[Depends(require_device_key)])
async def post_reading(reading: ReadingIn, background_tasks: BackgroundTasks) -> dict[str, bool]:
    _, outgoing = await asyncio.to_thread(store_reading, reading)
    for notification in outgoing:
        background_tasks.add_task(send_telegram_notification, notification)
    return {"ok": True}


@app.get("/api/readings")
def get_readings(
    device_id: str = Query(min_length=1, max_length=64, pattern=config.DEVICE_ID_PATTERN),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    return {"readings": storage.readings(DB_PATH, device_id, limit)}


@app.get("/api/status")
def get_status() -> dict[str, Any]:
    return get_status_data()


@app.get("/api/alerts")
def get_alerts(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    return {"alerts": storage.alerts(DB_PATH, limit)}


@app.get("/api/commands", dependencies=[Depends(require_device_key)])
def get_pending_commands(
    device_id: str = Query(min_length=1, max_length=64, pattern=config.DEVICE_ID_PATTERN),
) -> dict[str, Any]:
    return {"commands": storage.pending_commands(DB_PATH, device_id)}


@app.post("/api/commands/{command_id}/ack", dependencies=[Depends(require_device_key)])
def acknowledge_command(command_id: int) -> dict[str, bool]:
    if command_id < 1 or not storage.acknowledge_command(DB_PATH, command_id):
        raise HTTPException(status_code=404, detail="Command not found")
    return {"ok": True}


@app.post("/api/commands", dependencies=[Depends(require_admin_token)])
def create_command(command: CommandIn) -> dict[str, Any]:
    return {"ok": True, "id": storage.create_command(DB_PATH, command)}


@app.get("/api/commands/history", dependencies=[Depends(require_admin_token)])
def command_history(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    return {"commands": storage.command_history(DB_PATH, limit)}
