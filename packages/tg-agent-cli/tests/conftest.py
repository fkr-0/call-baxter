from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tg_agent_cli.store.db import Database


@pytest.fixture
def tg_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "tg.db")
    db.init_schema()
    return db


class FakeTelegramApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.webhook_info: dict[str, Any] = {
            "url": "",
            "has_custom_certificate": False,
            "pending_update_count": 0,
            "allowed_updates": [],
        }
        self.raise_on_send_message: Exception | None = None

    def get_me(self) -> dict[str, Any]:
        self.calls.append(("get_me", {}))
        return {"id": 123456, "username": "test_bot", "first_name": "Test", "is_bot": True}

    def get_webhook_info(self) -> dict[str, Any]:
        self.calls.append(("get_webhook_info", {}))
        return dict(self.webhook_info)

    def send_message(self, *, chat_id: int, text: str, reply_to_message_id: int | None = None) -> dict[str, Any]:
        payload = {"chat_id": chat_id, "text": text}
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id
        self.calls.append(("send_message", payload))
        if self.raise_on_send_message is not None:
            raise self.raise_on_send_message
        return {"message_id": 55}


@pytest.fixture
def fake_telegram_api() -> FakeTelegramApi:
    return FakeTelegramApi()
