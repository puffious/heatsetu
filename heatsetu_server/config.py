"""Runtime configuration loaded from environment / .env."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

API_KEY = os.getenv("API_KEY", "change-me-device-key")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "change-me-admin-token")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
DB_PATH = Path(os.getenv("DATABASE_PATH", str(BASE_DIR / "heatsetu.db")))

OFFLINE_AFTER_SECONDS = 30
TELEGRAM_COOLDOWN_SECONDS = 120
MAX_ROWS = 50_000
RETENTION_SECONDS = 7 * 24 * 60 * 60
RISK_ORDER = {"green": 0, "amber": 1, "red": 2, "extreme": 3}
DEVICE_ID_PATTERN = r"^[A-Za-z0-9_.-]+$"
