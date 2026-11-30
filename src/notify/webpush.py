"""Browser push notifications for subscriptions registered by the web app (web/views/settings.php)."""
from __future__ import annotations

import asyncio
import json
import logging
import re

from src.config import VAPID_PRIVATE_KEY, VAPID_SUBJECT
from src.db.repository import Repository

logger = logging.getLogger(__name__)

_TAGS = re.compile(r"<[^>]+>")


class WebPusher:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo
        self.enabled = bool(VAPID_PRIVATE_KEY)

    async def send(self, user_id: int, text: str, *, url: str = "?p=dashboard") -> None:
        """Push `text` to every browser the user subscribed. Never raises; dead endpoints are removed."""
        if not self.enabled:
            return
        try:
            subscriptions = await self.repo.get_push_subscriptions(user_id)
        except Exception:
            logger.exception("Loading push subscriptions failed")
            return
        if not subscriptions:
            return
        plain = _TAGS.sub("", text).strip()
        title, _, body = plain.partition("\n")
        payload = json.dumps({"title": title or "Stockbot", "body": body, "url": url}, ensure_ascii=False)
        for sub in subscriptions:
            await self._send_one(sub, payload)

    async def _send_one(self, sub: dict, payload: str) -> None:
        from pywebpush import WebPushException, webpush

        try:
            await asyncio.to_thread(
                webpush,
                subscription_info=sub,
                data=payload,
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims={"sub": VAPID_SUBJECT},
                ttl=3600,
                timeout=10,
            )
        except WebPushException as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status in (404, 410):
                await self.repo.delete_push_subscription(sub["endpoint"])
                logger.info("Removed expired push subscription")
            else:
                logger.warning("Web push failed (%s): %s", status, exc)
        except Exception:
            logger.exception("Web push failed")
