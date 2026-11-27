"""SQLite persistence and alert transition logic.

No FastAPI objects live here. Routes can change without touching SQL, and a
different sensor/display does not affect backend storage.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import MAX_ROWS, OFFLINE_AFTER_SECONDS, RETENTION_SECONDS, RISK_ORDER
from .models import CommandIn, ReadingIn


def utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS readings (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id   TEXT NOT NULL,
                temp_c      REAL,
                humidity    REAL,
                wbgt_est    REAL,
                risk        TEXT NOT NULL,
                demo_mode   INTEGER NOT NULL,
                uptime_s    INTEGER NOT NULL,
                rssi        INTEGER NOT NULL,
                received_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_readings_device_time
                ON readings(device_id, received_at);

            CREATE TABLE IF NOT EXISTS devices (
                device_id    TEXT PRIMARY KEY,
                last_seen    REAL NOT NULL,
                current_risk TEXT NOT NULL,
                online       INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS alerts (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id  TEXT NOT NULL,
                event      TEXT NOT NULL,
                level      TEXT,
                message    TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts(created_at);

            CREATE TABLE IF NOT EXISTS commands (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id    TEXT NOT NULL,
                type         TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at   REAL NOT NULL,
                acked_at     REAL
            );
            CREATE INDEX IF NOT EXISTS idx_commands_device_pending
                ON commands(device_id, acked_at, created_at);
            """
        )
        cleanup_old_readings(db, time.time())


def cleanup_old_readings(db: sqlite3.Connection, now: float) -> None:
    db.execute("DELETE FROM readings WHERE received_at < ?", (now - RETENTION_SECONDS,))
    count = db.execute("SELECT COUNT(*) AS count FROM readings").fetchone()["count"]
    if count > MAX_ROWS:
        db.execute(
            "DELETE FROM readings WHERE id IN "
            "(SELECT id FROM readings ORDER BY id ASC LIMIT ?)",
            (count - MAX_ROWS,),
        )


def add_alert(
    db: sqlite3.Connection,
    *,
    device_id: str,
    event: str,
    level: str | None,
    message: str,
    now: float,
) -> dict[str, Any]:
    cursor = db.execute(
        "INSERT INTO alerts(device_id,event,level,message,created_at) VALUES(?,?,?,?,?)",
        (device_id, event, level, message, now),
    )
    return {
        "id": cursor.lastrowid,
        "device_id": device_id,
        "event": event,
        "level": level,
        "message": message,
        "created_at": now,
    }


def risk_transition_alert(
    db: sqlite3.Connection,
    *,
    previous: str | None,
    current: str,
    reading: ReadingIn,
    now: float,
) -> dict[str, Any] | None:
    if previous == current:
        return None
    device_id = reading.device_id
    if current == "error":
        return add_alert(
            db, device_id=device_id, event="sensor_error", level="error",
            message=f"Sensor error at {device_id}", now=now,
        )
    if previous is None:  # healthy first sample establishes a quiet baseline
        return None
    if previous == "error":
        return add_alert(
            db, device_id=device_id, event="cleared", level=current,
            message=f"Sensor recovered at {device_id}; risk is {current.upper()}", now=now,
        )
    if RISK_ORDER[current] > RISK_ORDER[previous]:
        event = "alert"
        message = f"Heat risk at {device_id} changed from {previous.upper()} to {current.upper()}"
    else:
        event = "cleared"
        message = f"Heat risk at {device_id} eased from {previous.upper()} to {current.upper()}"
    return add_alert(
        db, device_id=device_id, event=event, level=current, message=message, now=now,
    )


def store_reading(db_path: Path, reading: ReadingIn) -> tuple[int, list[dict[str, Any]]]:
    now = time.time()
    notifications: list[dict[str, Any]] = []
    with connect(db_path) as db:
        previous_row = db.execute(
            "SELECT last_seen,current_risk,online FROM devices WHERE device_id=?",
            (reading.device_id,),
        ).fetchone()
        cursor = db.execute(
            """INSERT INTO readings(
                   device_id,temp_c,humidity,wbgt_est,risk,demo_mode,uptime_s,rssi,received_at
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                reading.device_id, reading.temp_c, reading.humidity, reading.wbgt_est,
                reading.risk, int(reading.demo_mode), reading.uptime_s, reading.rssi, now,
            ),
        )
        previous_risk = previous_row["current_risk"] if previous_row else None
        if previous_row:
            stale_gap = now - float(previous_row["last_seen"]) > OFFLINE_AFTER_SECONDS
            # A sample can arrive after the 30 s boundary but just before the
            # five-second monitor notices it. Preserve both sides of that
            # outage rather than recording only "back online".
            if stale_gap and bool(previous_row["online"]):
                add_alert(
                    db, device_id=reading.device_id, event="offline",
                    level=previous_risk,
                    message=f"Device {reading.device_id} was offline (no data for 30 seconds)",
                    now=float(previous_row["last_seen"]) + OFFLINE_AFTER_SECONDS,
                )
        if previous_row and (
            not bool(previous_row["online"])
            or now - float(previous_row["last_seen"]) > OFFLINE_AFTER_SECONDS
        ):
            add_alert(
                db, device_id=reading.device_id, event="back_online", level=reading.risk,
                message=f"Device {reading.device_id} is back online", now=now,
            )

        transition = risk_transition_alert(
            db, previous=previous_risk, current=reading.risk, reading=reading, now=now,
        )
        if transition and (
            (transition["event"] == "alert" and reading.risk in {"red", "extreme"})
            or transition["event"] == "cleared"
        ):
            transition["reading"] = reading.model_dump()
            transition["previous_risk"] = previous_risk
            notifications.append(transition)

        db.execute(
            """INSERT INTO devices(device_id,last_seen,current_risk,online)
               VALUES(?,?,?,1)
               ON CONFLICT(device_id) DO UPDATE SET
                 last_seen=excluded.last_seen,
                 current_risk=excluded.current_risk,
                 online=1""",
            (reading.device_id, now, reading.risk),
        )
        if cursor.lastrowid and cursor.lastrowid % 100 == 0:
            cleanup_old_readings(db, now)
    return int(cursor.lastrowid), notifications


def row_to_reading(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"], "device_id": row["device_id"], "temp_c": row["temp_c"],
        "humidity": row["humidity"], "wbgt_est": row["wbgt_est"], "risk": row["risk"],
        "demo_mode": bool(row["demo_mode"]), "uptime_s": row["uptime_s"],
        "rssi": row["rssi"], "received_at": utc_iso(row["received_at"]),
    }


def row_to_command(
    row: sqlite3.Row, *, include_device_id: bool = True,
) -> dict[str, Any]:
    command = {
        "id": row["id"], "type": row["type"],
        **json.loads(row["payload_json"]),
    }
    if include_device_id:
        command["device_id"] = row["device_id"]
    if "created_at" in row.keys():
        command.update({
            "status": "acked" if row["acked_at"] is not None else "pending",
            "created_at": utc_iso(row["created_at"]),
            "acked_at": utc_iso(row["acked_at"]) if row["acked_at"] is not None else None,
        })
    return command


def status_data(db_path: Path) -> dict[str, Any]:
    now = time.time()
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with connect(db_path) as db:
        rows = db.execute(
            """SELECT r.* FROM readings AS r
               JOIN (SELECT device_id,MAX(id) AS latest_id FROM readings GROUP BY device_id) latest
                 ON latest.latest_id=r.id
               ORDER BY r.device_id"""
        ).fetchall()
        counts = {
            row["device_id"]: row["count"]
            for row in db.execute(
                "SELECT device_id,COUNT(*) AS count FROM alerts "
                "WHERE event IN ('alert','sensor_error','offline') AND created_at>=? "
                "GROUP BY device_id", (today_start,),
            ).fetchall()
        }
    devices = []
    for row in rows:
        seconds_ago = max(0.0, now - float(row["received_at"]))
        devices.append({
            "device_id": row["device_id"],
            "latest": row_to_reading(row),
            "online": seconds_ago < OFFLINE_AFTER_SECONDS,
            "last_seen_seconds_ago": round(seconds_ago, 1),
            "current_risk": row["risk"],
            "alerts_today": counts.get(row["device_id"], 0),
        })
    return {"devices": devices, "server_time": utc_iso(now)}


def mark_stale_devices_offline(db_path: Path) -> None:
    now = time.time()
    with connect(db_path) as db:
        rows = db.execute(
            "SELECT device_id,current_risk FROM devices WHERE online=1 AND last_seen<=?",
            (now - OFFLINE_AFTER_SECONDS,),
        ).fetchall()
        for row in rows:
            updated = db.execute(
                "UPDATE devices SET online=0 WHERE device_id=? AND online=1", (row["device_id"],),
            )
            if updated.rowcount:
                add_alert(
                    db, device_id=row["device_id"], event="offline", level=row["current_risk"],
                    message=f"Device {row['device_id']} is offline (no data for 30 seconds)", now=now,
                )


def readings(db_path: Path, device_id: str, limit: int) -> list[dict[str, Any]]:
    with connect(db_path) as db:
        rows = db.execute(
            "SELECT * FROM readings WHERE device_id=? ORDER BY received_at DESC LIMIT ?",
            (device_id, limit),
        ).fetchall()
    return [row_to_reading(row) for row in reversed(rows)]


def alerts(db_path: Path, limit: int) -> list[dict[str, Any]]:
    with connect(db_path) as db:
        rows = db.execute("SELECT * FROM alerts ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [{
        "id": row["id"], "device_id": row["device_id"], "event": row["event"],
        "level": row["level"], "message": row["message"],
        "created_at": utc_iso(row["created_at"]),
    } for row in rows]


def pending_commands(db_path: Path, device_id: str) -> list[dict[str, Any]]:
    with connect(db_path) as db:
        rows = db.execute(
            "SELECT id,device_id,type,payload_json FROM commands "
            "WHERE device_id=? AND acked_at IS NULL ORDER BY created_at ASC,id ASC",
            (device_id,),
        ).fetchall()
    # device_id is already supplied by the query. Omit it from the wire result
    # so the device response matches the documented ESP32 contract exactly.
    return [row_to_command(row, include_device_id=False) for row in rows]


def acknowledge_command(db_path: Path, command_id: int) -> bool:
    with connect(db_path) as db:
        row = db.execute("SELECT acked_at FROM commands WHERE id=?", (command_id,)).fetchone()
        if row is None:
            return False
        if row["acked_at"] is None:
            db.execute("UPDATE commands SET acked_at=? WHERE id=?", (time.time(), command_id))
    return True


def create_command(db_path: Path, command: CommandIn) -> int:
    with connect(db_path) as db:
        cursor = db.execute(
            "INSERT INTO commands(device_id,type,payload_json,created_at) VALUES(?,?,?,?)",
            (
                command.device_id, command.type,
                json.dumps(command.command_payload(), separators=(",", ":")), time.time(),
            ),
        )
    return int(cursor.lastrowid)


def command_history(db_path: Path, limit: int) -> list[dict[str, Any]]:
    with connect(db_path) as db:
        rows = db.execute(
            "SELECT * FROM commands ORDER BY created_at DESC,id DESC LIMIT ?", (limit,),
        ).fetchall()
    return [row_to_command(row) for row in rows]
