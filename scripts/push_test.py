"""Send a test Web Push through the real path (bot -> push service -> browser) to every subscribed browser.

Usage: python -m scripts.push_test [telegram_id]   (defaults to WEB_TELEGRAM_ID from .env)
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys

from src.config import VAPID_PRIVATE_KEY
from src.db.repository import Repository
from src.notify.webpush import WebPusher


async def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raw = sys.argv[1] if len(sys.argv) > 1 else os.getenv("WEB_TELEGRAM_ID", "")
    if not raw.isdigit():
        print("Pass a Telegram user id or set WEB_TELEGRAM_ID in .env")
        return 1
    if not VAPID_PRIVATE_KEY:
        print("VAPID_PRIVATE_KEY is not set in .env (run: python -m scripts.gen_vapid_keys)")
        return 1
    repo = Repository()
    await repo.init()
    try:
        subs = await repo.get_push_subscriptions(int(raw))
        print(f"{len(subs)} subscribed browser(s) for user {raw}")
        if not subs:
            print("Enable notifications in the web app first: Settings -> browser notifications")
            return 1
        await WebPusher(repo).send(int(raw), "🔔 Stockbot\nבדיקת התראה מהשרת", url="?p=settings")
        print("Sent. Failures, if any, are logged above as WARNING.")
        return 0
    finally:
        await repo.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
