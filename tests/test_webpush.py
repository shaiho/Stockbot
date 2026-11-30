"""WebPusher strips Telegram HTML, splits title/body, and drops endpoints the push service says are gone."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pywebpush

from src.notify import webpush as wp


class FakeRepo:
    def __init__(self) -> None:
        self.subs = [
            {"endpoint": "https://push.example/alive", "keys": {"p256dh": "k", "auth": "a"}},
            {"endpoint": "https://push.example/gone", "keys": {"p256dh": "k", "auth": "a"}},
        ]
        self.deleted: list[str] = []

    async def get_push_subscriptions(self, user_id: int) -> list[dict]:
        return self.subs

    async def delete_push_subscription(self, endpoint: str) -> None:
        self.deleted.append(endpoint)


def test_send_payload_and_cleanup(monkeypatch) -> None:
    sent: list[dict] = []

    def fake_webpush(subscription_info, data, **kwargs):
        if subscription_info["endpoint"].endswith("gone"):
            raise pywebpush.WebPushException("gone", response=SimpleNamespace(status_code=410))
        sent.append(json.loads(data))

    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
    repo = FakeRepo()
    pusher = wp.WebPusher(repo)  # type: ignore[arg-type]
    pusher.enabled = True
    asyncio.run(pusher.send(1, "<b>🔔 Alert</b>\nNVD +6.1%", url="?p=alerts"))
    assert sent == [{"title": "🔔 Alert", "body": "NVD +6.1%", "url": "?p=alerts"}]
    assert repo.deleted == ["https://push.example/gone"]
