#!/usr/bin/env python3
"""Production-style entry point that reads PORT from HeatSetu's .env file."""

from __future__ import annotations

import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def configured_port() -> int:
    raw = os.getenv("PORT", "8000")
    try:
        port = int(raw)
    except ValueError as exc:
        raise SystemExit(f"PORT must be an integer, got {raw!r}") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("PORT must be between 1 and 65535")
    return port


if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=configured_port(), log_level="info")
