from __future__ import annotations

from typing import Any


def test_wordpress_plugin_shared_registry_fixture(wp_registry: Any) -> None:
    wp_registry.add_action_type(type("Definition", (), {"kind": "demo.action"})(), executor=object())

    assert "demo.action" in wp_registry.actions


def test_wordpress_plugin_shared_telegram_gateway_factory(fake_telegram_gateway_factory: Any) -> None:
    gateway = fake_telegram_gateway_factory({})

    assert gateway.get_file("photo-big") == {"file_path": "files/photo-big.jpg"}
    assert gateway.download_file_bytes("files/photo-big.jpg") == b"bytes:files/photo-big.jpg"
