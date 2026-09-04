from __future__ import annotations

import httpx
from call_baxter.models import ActionInvocation
from call_baxter.registry import Registry

from cb_social_plugin.mastodon import register


def test_media_group_stages_and_flushes_once(tmp_path) -> None:
    state_path = str(tmp_path / "social.db")
    registry = Registry()
    register(registry, {"state_db_path": state_path, "media_group_wait_seconds": 2})

    def item(message_id: int, update_id: int, text: str) -> ActionInvocation:
        return ActionInvocation(
            kind="mastodon.mirror_telegram_message",
            args={
                "now_epoch": 100,
                "message": {
                    "message_id": message_id,
                    "date": 50,
                    "chat": {"id": 4},
                    "media_group_id": "g1",
                    "text": text,
                },
            },
        )

    first = registry.action_executors["mastodon.mirror_telegram_message"](
        item(1, 1, "one"), object()
    )
    second = registry.action_executors["mastodon.mirror_telegram_message"](
        item(2, 2, "two"), object()
    )
    assert first.code == "mastodon.deferred"
    assert second.outputs["part_count"] == 2

    dry = registry.action_executors["mastodon.flush_due_media_groups"](
        ActionInvocation(
            kind="mastodon.flush_due_media_groups",
            args={"now_epoch": 103, "dry_run": True},
        ),
        object(),
    )
    assert dry.outputs["publication_keys"] == ["tg-media-group:4:g1"]
    assert dry.outputs["published_count"] == 0


def test_media_only_message_is_publishable_in_dry_run() -> None:
    registry = Registry()
    register(registry, {})

    result = registry.action_executors["mastodon.mirror_telegram_message"](
        ActionInvocation(
            kind="mastodon.mirror_telegram_message",
            args={
                "dry_run": True,
                "message": {
                    "message_id": 8,
                    "date": 50,
                    "chat": {"id": 4},
                    "photo": [
                        {"file_id": "small", "file_unique_id": "s", "width": 100, "height": 100},
                        {
                            "file_id": "large",
                            "file_unique_id": "l",
                            "width": 1000,
                            "height": 1000,
                        },
                    ],
                },
            },
        ),
        object(),
    )

    assert result.code == "mastodon.dry_run"
    assert result.outputs["text"] == ""
    assert result.outputs["media_count"] == 1


def test_source_version_prevents_duplicate_create_and_stale_edit(tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "101", "url": "https://social.example/@me/101"})

    registry = Registry()
    register(
        registry,
        {
            "base_url": "https://social.example",
            "access_token": "token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
        },
    )
    base = {"message_id": 5, "date": 100, "chat": {"id": 3}}
    create = ActionInvocation(
        kind="mastodon.mirror_telegram_message",
        args={"update": {"update_id": 10, "message": {**base, "text": "first"}}},
    )
    duplicate = ActionInvocation(
        kind="mastodon.mirror_telegram_message",
        args={"update": {"update_id": 10, "message": {**base, "text": "first"}}},
    )
    stale_edit = ActionInvocation(
        kind="mastodon.mirror_telegram_message",
        args={
            "update": {
                "update_id": 9,
                "edited_message": {**base, "edit_date": 99, "text": "older edit"},
            }
        },
    )

    assert registry.action_executors["mastodon.mirror_telegram_message"](create, object()).code == "mastodon.post.created"
    duplicate_result = registry.action_executors["mastodon.mirror_telegram_message"](
        duplicate, object()
    )
    stale_result = registry.action_executors["mastodon.mirror_telegram_message"](
        stale_edit, object()
    )

    assert duplicate_result.outputs["reason"] == "already_mirrored"
    assert stale_result.outputs["reason"] == "stale_edit"
    assert len(requests) == 1


def test_media_group_real_flush_publishes_once_and_deletes_staging(tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "202", "url": "https://social.example/@me/202"})

    state_path = str(tmp_path / "social.db")
    registry = Registry()
    register(
        registry,
        {
            "base_url": "https://social.example",
            "access_token": "token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": state_path,
            "media_group_wait_seconds": 2,
        },
    )

    for message_id, text in ((1, "one"), (2, "two"), (2, "two")):
        staged = registry.action_executors["mastodon.mirror_telegram_message"](
            ActionInvocation(
                kind="mastodon.mirror_telegram_message",
                args={
                    "now_epoch": 100,
                    "message": {
                        "message_id": message_id,
                        "date": 50,
                        "chat": {"id": 4},
                        "media_group_id": "g2",
                        "text": text,
                    },
                },
            ),
            object(),
        )
        assert staged.code == "mastodon.deferred"

    flush = ActionInvocation(
        kind="mastodon.flush_due_media_groups",
        args={"now_epoch": 103},
    )
    first = registry.action_executors["mastodon.flush_due_media_groups"](flush, object())
    second = registry.action_executors["mastodon.flush_due_media_groups"](flush, object())

    assert first.outputs["published_count"] == 1
    assert first.outputs["publication_keys"] == ["tg-media-group:4:g2"]
    assert second.outputs["published_count"] == 0
    assert len(requests) == 1
