"""Optional Telegram adapter.

The alert transition is already committed before this runs. Network failures are
therefore warnings only and can never reject an ESP32 reading.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from .config import TELEGRAM_COOLDOWN_SECONDS

logger = logging.getLogger("heatsetu.telegram")
last_sent: dict[tuple[str, str], float] = {}
_lock: asyncio.Lock | None = None


def message_for(notification: dict[str, Any]) -> str:
    reading = notification.get("reading", {})
    device_id = notification["device_id"]
    level = notification.get("level") or "unknown"
    if notification["event"] == "cleared":
        previous = str(notification.get("previous_risk") or "alert").upper()
        return f"CLEARED at {device_id}: {previous} condition has eased; current risk is {level.upper()}."

    temp = reading.get("temp_c")
    humidity = reading.get("humidity")
    wbgt = reading.get("wbgt_est")
    measurements = (
        f"temp {temp:.1f}C, humidity {humidity:.0f}%, est. WBGT {wbgt:.1f}"
        if temp is not None and humidity is not None and wbgt is not None
        else "sensor measurements unavailable"
    )
    if level == "extreme":
        return (
            f"EXTREME heat risk at {device_id}: {measurements}. "
            "STOP strenuous activity, move to shade, cool down and drink water now."
        )
    return f"RED heat risk at {device_id}: {measurements}. Take shade breaks and water."


async def send(
    notification: dict[str, Any], *, bot_token: str, chat_id: str,
) -> None:
    if not bot_token or not chat_id:
        logger.warning("Telegram is not configured; alert was stored locally")
        return

    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    device_id = notification["device_id"]
    cooldown_level = str(notification.get("level") or notification["event"])
    key = (device_id, cooldown_level)
    now = time.monotonic()
    async with _lock:
        if now - last_sent.get(key, -TELEGRAM_COOLDOWN_SECONDS) < TELEGRAM_COOLDOWN_SECONDS:
            logger.info("Telegram cooldown suppressed %s for %s", cooldown_level, device_id)
            return
        last_sent[key] = now

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={"chat_id": chat_id, "text": message_for(notification)},
            )
            response.raise_for_status()
        logger.info("Telegram notification sent for %s", device_id)
    except Exception as exc:  # optional integration must not affect ingestion
        logger.warning("Telegram send failed: %s", exc)
