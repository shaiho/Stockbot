from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
LOCALES_DIR = BASE_DIR / "locales"
DATA_DIR = BASE_DIR / "data"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
DATABASE_PATH = Path(os.getenv("DATABASE_PATH", str(DATA_DIR / "stockbot.db")))
TIMEZONE = os.getenv("TIMEZONE", "Asia/Jerusalem")

MAX_PORTFOLIOS_PER_USER = 5
PRICE_CACHE_SECONDS = 300
MIN_ALERT_CHECK_MINUTES = int(os.getenv("MIN_ALERT_CHECK_MINUTES", "1"))
QUOTE_RATE_LIMIT_PER_MINUTE = int(os.getenv("QUOTE_RATE_LIMIT_PER_MINUTE", "55"))
NEWS_CACHE_SECONDS = int(os.getenv("NEWS_CACHE_SECONDS", "3600"))
MARKET_EVENTS_CHECK_MINUTES = int(os.getenv("MARKET_EVENTS_CHECK_MINUTES", "5"))
COMBINED_REPORT_TIME = os.getenv("COMBINED_REPORT_TIME", "11:05")
HOLIDAY_REFRESH_DAYS = int(os.getenv("HOLIDAY_REFRESH_DAYS", "7"))
# Web Push (browser notifications from the web app). Generate with: python -m scripts.gen_vapid_keys
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:admin@localhost")


def _parse_admin_ids() -> frozenset[int]:
    raw = os.getenv("ADMIN_TELEGRAM_IDS", "")
    ids: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    return frozenset(ids)


ADMIN_TELEGRAM_IDS = _parse_admin_ids()
