from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest
from call_baxter.models import ActionInvocation
from call_baxter.registry import Registry

from cb_social_plugin.mastodon import register


def test_mastodon_mirror_creates_with_idempotency_and_edits_in_place(tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["authorization"] == "Bearer masto-token"
        fields = parse_qs(request.read().decode("utf-8"))
        if request.method == "POST":
            assert request.url.path == "/api/v1/statuses"
            assert request.headers.get("idempotency-key")
            assert fields["status"] == ["first"]
            return httpx.Response(
                200,
                json={"id": "101", "url": "https://social.example/@me/101", "uri": "tag:101"},
            )
        assert request.method == "PUT"
        assert request.url.path == "/api/v1/statuses/101"
        assert fields["status"] == ["second"]
        return httpx.Response(
            200,
            json={"id": "101", "url": "https://social.example/@me/101", "uri": "tag:101"},
        )

    registry = Registry()
    register(
        registry,
        {
            "base_url": "https://social.example",
            "access_token": "masto-token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
        },
    )
    create = ActionInvocation(
        kind="mastodon.mirror_telegram_message",
        args={
            "update": {
                "update_id": 1,
                "message": {"message_id": 5, "date": 20, "chat": {"id": 3}, "text": "first"},
            }
        },
    )
    edit = ActionInvocation(
        kind="mastodon.mirror_telegram_message",
        args={
            "update": {
                "update_id": 2,
                "edited_message": {
                    "message_id": 5,
                    "date": 20,
                    "edit_date": 21,
                    "chat": {"id": 3},
                    "text": "second",
                },
            }
        },
    )
    assert registry.action_executors["mastodon.mirror_telegram_message"](create, object()).code == "mastodon.post.created"
    assert registry.action_executors["mastodon.mirror_telegram_message"](edit, object()).code == "mastodon.post.updated"
    assert [request.method for request in requests] == ["POST", "PUT"]


def test_mastodon_native_create_encodes_media_ids() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        fields = parse_qs(request.read().decode("utf-8"))
        assert fields["media_ids[]"] == ["10", "11"]
        assert fields["visibility"] == ["unlisted"]
        return httpx.Response(200, json={"id": "9", "url": "https://m/9", "uri": "u:9"})

    registry = Registry()
    register(
        registry,
        {
            "base_url": "https://m",
            "access_token": "t",
            "http_transport": httpx.MockTransport(handler),
        },
    )
    result = registry.action_executors["mastodon.create_post"](
        ActionInvocation(
            kind="mastodon.create_post",
            args={"text": "hi", "media_ids": [10, 11], "visibility": "unlisted"},
        ),
        object(),
    )
    assert result.outputs["post_id"] == "9"


def test_mastodon_rate_limit_error_is_not_swallowed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "15"}, json={"error": "slow down"})

    registry = Registry()
    register(
        registry,
        {
            "base_url": "https://m",
            "access_token": "t",
            "http_transport": httpx.MockTransport(handler),
        },
    )

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        registry.action_executors["mastodon.create_post"](
            ActionInvocation(kind="mastodon.create_post", args={"text": "rate limited"}),
            object(),
        )

    assert excinfo.value.response.status_code == 429
    assert excinfo.value.response.headers["Retry-After"] == "15"
