from __future__ import annotations

import json
from typing import Any

import httpx

from call_baxter.models import ActionInvocation
from cb_wordpress_plugin.plugin import register


class FakeRegistry:
    def __init__(self) -> None:
        self.actions: dict[str, Any] = {}

    def add_action_type(self, definition: Any, executor: Any = None) -> None:
        self.actions[definition.kind] = executor


class FlakyTelegramGateway:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0
        self.closed = False

    def get_file(self, file_id: str) -> dict[str, Any]:
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("temporary Telegram failure")
        return {"file_path": f"files/{file_id}.jpg"}

    def download_file_bytes(self, file_path: str) -> bytes:
        assert file_path == "files/photo-big.jpg"
        return b"jpeg-bytes"

    def close(self) -> None:
        self.closed = True


def _photo_action(message_id: int, text: str = "Gallery") -> ActionInvocation:
    return ActionInvocation(
        kind="wordpress.mirror_telegram_message",
        args={
            "message": {
                "message_id": message_id,
                "text": text,
                "chat": {"id": -1001, "type": "channel"},
                "photo": [
                    {
                        "file_id": "photo-big",
                        "file_unique_id": "big",
                        "width": 100,
                        "height": 100,
                    }
                ],
            }
        },
    )


def test_mirror_retries_media_and_can_keep_first_image_in_gallery() -> None:
    gateway = FlakyTelegramGateway(failures=1)
    post_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/media"):
            return httpx.Response(
                201,
                json={"id": 501, "source_url": "https://wp.local/uploads/photo-big.jpg"},
            )
        if request.url.path.endswith("/posts"):
            post_payloads.append(json.loads(request.read()))
            return httpx.Response(
                201,
                json={
                    "id": 702,
                    "link": "https://wp.local/post/gallery",
                    "title": {"rendered": "Gallery"},
                    "content": {"rendered": "<p>Gallery</p>"},
                },
            )
        raise AssertionError(f"unexpected path: {request.url.path}")

    registry = FakeRegistry()
    register(
        registry,
        {
            "base_url": "https://wp.local",
            "username": "bot",
            "app_password": "app-pass",
            "http_transport": httpx.MockTransport(handler),
            "telegram_gateway_factory": lambda _config: gateway,
            "media_retry_attempts": 2,
            "media_retry_backoff_seconds": 0,
            "use_featured_media": False,
        },
    )

    result = registry.actions["wordpress.mirror_telegram_message"](_photo_action(101), object())

    assert result.ok is True
    assert gateway.calls == 2
    assert gateway.closed is True
    assert "featured_media" not in post_payloads[0]
    assert "https://wp.local/uploads/photo-big.jpg" in post_payloads[0]["content"]


def test_media_failure_is_nonfatal_and_reported() -> None:
    gateway = FlakyTelegramGateway(failures=10)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/posts")
        return httpx.Response(
            201,
            json={
                "id": 703,
                "link": "https://wp.local/post/text-survives",
                "title": {"rendered": "Text survives"},
                "content": {"rendered": "<p>Text survives</p>"},
            },
        )

    registry = FakeRegistry()
    register(
        registry,
        {
            "base_url": "https://wp.local",
            "username": "bot",
            "app_password": "app-pass",
            "http_transport": httpx.MockTransport(handler),
            "telegram_gateway_factory": lambda _config: gateway,
            "media_retry_attempts": 2,
        },
    )

    result = registry.actions["wordpress.mirror_telegram_message"](
        _photo_action(102, "Text survives"), object()
    )

    assert result.ok is True
    assert result.outputs["post_id"] == 703
    assert result.outputs["media_errors"][0]["file_id"] == "photo-big"
    assert gateway.calls == 2


def test_legacy_wordpress_defaults_and_dry_run_are_honored() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = json.loads(request.read())
        assert request.url.path.endswith("/pages")
        assert payload["categories"] == [4, 9]
        assert payload["tags"] == [3, 8]
        assert payload["author"] == 12
        return httpx.Response(
            201,
            json={
                "id": 704,
                "link": "https://wp.local/page/defaults",
                "title": {"rendered": "Defaults"},
                "content": {"rendered": "<p>Defaults</p>"},
            },
        )

    registry = FakeRegistry()
    register(
        registry,
        {
            "base_url": "https://wp.local",
            "username": "bot",
            "app_password": "app-pass",
            "http_transport": httpx.MockTransport(handler),
            "post_type": "page",
            "categories": [4, 9],
            "tags": [3, 8],
            "default_author": 12,
        },
    )
    action = ActionInvocation(
        kind="wordpress.mirror_telegram_message",
        args={
            "message": {
                "message_id": 103,
                "text": "Defaults",
                "chat": {"id": -1001},
            }
        },
    )
    result = registry.actions["wordpress.mirror_telegram_message"](action, object())
    assert result.outputs["post_id"] == 704
    assert len(requests) == 1

    dry_registry = FakeRegistry()
    register(
        dry_registry,
        {
            "base_url": "https://wp.local",
            "username": "bot",
            "app_password": "app-pass",
            "dry_run": True,
            "post_type": "page",
            "http_transport": httpx.MockTransport(
                lambda request: (_ for _ in ()).throw(AssertionError("no request expected"))
            ),
        },
    )
    dry_result = dry_registry.actions["wordpress.mirror_telegram_message"](action, object())
    assert dry_result.code == "wordpress.dry_run"
    assert dry_result.outputs["post_type"] == "page"


def test_legacy_chat_and_channel_filters_are_honored() -> None:
    registry = FakeRegistry()
    register(
        registry,
        {
            "base_url": "https://wp.local",
            "username": "bot",
            "app_password": "app-pass",
            "allowed_chat_ids": [-1002],
            "require_channel_post": True,
        },
    )
    action = ActionInvocation(
        kind="wordpress.mirror_telegram_message",
        args={
            "message": {
                "message_id": 104,
                "text": "Not allowed",
                "chat": {"id": -1001, "type": "channel", "username": "other"},
            }
        },
    )
    result = registry.actions["wordpress.mirror_telegram_message"](action, object())
    assert result.code == "wordpress.skipped"
    assert result.outputs["reason"] == "chat_not_allowed"


def test_generic_create_post_and_upload_media_actions() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/media"):
            assert request.read() == b"raw-media"
            return httpx.Response(
                201,
                json={"id": 801, "source_url": "https://wp.local/uploads/raw.bin"},
            )
        if request.url.path.endswith("/pages"):
            payload = json.loads(request.read())
            assert payload["title"] == "Direct page"
            assert payload["author"] == 12
            assert "slug" not in payload
            return httpx.Response(
                201,
                json={
                    "id": 802,
                    "link": "https://wp.local/page/direct",
                    "title": {"rendered": "Direct page"},
                    "content": {"rendered": "<p>Direct</p>"},
                },
            )
        raise AssertionError(f"unexpected request: {request.url.path}")

    registry = FakeRegistry()
    register(
        registry,
        {
            "base_url": "https://wp.local",
            "username": "bot",
            "app_password": "app-pass",
            "http_transport": httpx.MockTransport(handler),
            "default_author": 12,
            "post_type": "page",
        },
    )

    upload = registry.actions["wordpress.upload_media"](
        ActionInvocation(
            kind="wordpress.upload_media",
            args={
                "filename": "raw.bin",
                "content_type": "application/octet-stream",
                "data": b"raw-media",
            },
        ),
        object(),
    )
    assert upload.outputs["media_id"] == 801

    created = registry.actions["wordpress.create_post"](
        ActionInvocation(
            kind="wordpress.create_post",
            args={
                "title": "Direct page",
                "content_html": "<p>Direct</p>",
                "slug": "caller-supplied-slug-must-be-ignored",
                "status": "publish",
            },
        ),
        object(),
    )
    assert created.outputs["post_id"] == 802
    assert len(requests) == 2
