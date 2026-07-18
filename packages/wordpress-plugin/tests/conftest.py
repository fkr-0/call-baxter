from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest


@dataclass
class FakeRegistry:
    actions: dict[str, Any] = field(default_factory=dict)

    def add_action_type(self, definition: Any, executor: Any = None) -> None:
        self.actions[definition.kind] = executor


class FakeTelegramGateway:
    def get_file(self, file_id: str) -> dict[str, Any]:
        return {"file_path": f"files/{file_id}.jpg"}

    def download_file_bytes(self, file_path: str) -> bytes:
        return f"bytes:{file_path}".encode("utf-8")


@pytest.fixture
def wp_registry() -> FakeRegistry:
    return FakeRegistry()


@pytest.fixture
def fake_telegram_gateway_factory():
    return lambda _config: FakeTelegramGateway()
