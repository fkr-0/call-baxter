from __future__ import annotations

import json

import httpx
from call_baxter.models import ActionInvocation
from call_baxter.registry import Registry

from cb_social_plugin.x_plugin import register


def test_x_native_create_uses_v2_tweets() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/2/tweets"
        assert request.headers["authorization"] == "Bearer x-token"
        assert json.loads(request.read()) == {"text": "hello", "media": {"media_ids": ["1"]}}
        return httpx.Response(201, json={"data": {"id": "88", "text": "hello"}})

    registry = Registry()
    register(registry, {"access_token": "x-token", "http_transport": httpx.MockTransport(handler)})
    result = registry.action_executors["x.create_post"](
        ActionInvocation(kind="x.create_post", args={"text": "hello", "media_ids": [1]}),
        object(),
    )
    assert result.code == "x.post.created"
    assert result.outputs["post_id"] == "88"


def test_x_native_update_uses_edit_options() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/2/tweets"
        assert json.loads(request.read()) == {
            "text": "edited",
            "edit_options": {"previous_post_id": "88"},
        }
        return httpx.Response(201, json={"data": {"id": "89", "text": "edited"}})

    registry = Registry()
    register(registry, {"access_token": "x-token", "http_transport": httpx.MockTransport(handler)})
    result = registry.action_executors["x.update_post"](
        ActionInvocation(
            kind="x.update_post",
            args={"previous_post_id": "88", "text": "edited"},
        ),
        object(),
    )
    assert result.code == "x.post.updated"
    assert result.outputs == {"post_id": "89", "previous_post_id": "88"}


def test_x_mirror_edits_natively_by_default(tmp_path) -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        payload = json.loads(request.read())
        if len(calls) == 1:
            assert "edit_options" not in payload
            return httpx.Response(201, json={"data": {"id": "88"}})
        assert payload["edit_options"] == {"previous_post_id": "88"}
        return httpx.Response(201, json={"data": {"id": "89"}})

    registry = Registry()
    register(
        registry,
        {
            "access_token": "x-token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
        },
    )
    create = ActionInvocation(
        kind="x.mirror_telegram_message",
        args={
            "update": {
                "update_id": 1,
                "message": {"message_id": 2, "date": 10, "chat": {"id": 1}, "text": "first"},
            }
        },
    )
    edit = ActionInvocation(
        kind="x.mirror_telegram_message",
        args={
            "update": {
                "update_id": 2,
                "edited_message": {
                    "message_id": 2,
                    "date": 10,
                    "edit_date": 11,
                    "chat": {"id": 1},
                    "text": "second",
                },
            }
        },
    )
    created = registry.action_executors["x.mirror_telegram_message"](create, object())
    updated = registry.action_executors["x.mirror_telegram_message"](edit, object())
    assert created.code == "x.post.created"
    assert updated.code == "x.post.updated"
    assert updated.outputs["remote_id"] == "89"
    assert updated.outputs["previous_post_id"] == "88"
    assert calls == [("POST", "/2/tweets"), ("POST", "/2/tweets")]


def test_x_mirror_can_ignore_edits(tmp_path) -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(201, json={"data": {"id": "88"}})

    registry = Registry()
    register(
        registry,
        {
            "access_token": "x-token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
            "edit_policy": "ignore",
        },
    )
    base = {"message_id": 2, "date": 10, "chat": {"id": 1}}
    registry.action_executors["x.mirror_telegram_message"](
        ActionInvocation(
            kind="x.mirror_telegram_message",
            args={"update": {"update_id": 1, "message": {**base, "text": "first"}}},
        ),
        object(),
    )
    ignored = registry.action_executors["x.mirror_telegram_message"](
        ActionInvocation(
            kind="x.mirror_telegram_message",
            args={
                "update": {
                    "update_id": 2,
                    "edited_message": {**base, "edit_date": 11, "text": "second"},
                }
            },
        ),
        object(),
    )
    assert ignored.code == "x.skipped"
    assert ignored.outputs["reason"] == "edit_unsupported"
    assert calls == [("POST", "/2/tweets")]


def test_x_replace_edit_deletes_then_reposts(tmp_path) -> None:
    calls: list[tuple[str, str]] = []
    ids = iter(["88", "89"])

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "DELETE":
            return httpx.Response(200, json={"data": {"deleted": True}})
        return httpx.Response(201, json={"data": {"id": next(ids)}})

    registry = Registry()
    register(
        registry,
        {
            "access_token": "x-token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
            "edit_policy": "replace",
        },
    )
    base = {"message_id": 2, "date": 10, "chat": {"id": 1}}
    registry.action_executors["x.mirror_telegram_message"](
        ActionInvocation(
            kind="x.mirror_telegram_message",
            args={"update": {"update_id": 1, "message": {**base, "text": "first"}}},
        ),
        object(),
    )
    replaced = registry.action_executors["x.mirror_telegram_message"](
        ActionInvocation(
            kind="x.mirror_telegram_message",
            args={
                "update": {
                    "update_id": 2,
                    "edited_message": {**base, "edit_date": 11, "text": "second"},
                }
            },
        ),
        object(),
    )
    assert replaced.code == "x.post.replaced"
    assert replaced.outputs["remote_id"] == "89"
    assert calls == [("POST", "/2/tweets"), ("DELETE", "/2/tweets/88"), ("POST", "/2/tweets")]
