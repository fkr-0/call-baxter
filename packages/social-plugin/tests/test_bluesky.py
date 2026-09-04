from __future__ import annotations

import json

import httpx
import pytest
from call_baxter.models import ActionInvocation
from call_baxter.registry import Registry

from cb_social_plugin.bluesky import _link_facets, register


def test_bluesky_mirror_uses_deterministic_put_record_and_updates_same_rkey(tmp_path) -> None:
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read())
        requests.append({"path": request.url.path, "body": body})
        assert request.headers["authorization"] == "Bearer token"
        assert request.url.path.endswith("/com.atproto.repo.putRecord")
        rkey = str(body["rkey"])
        return httpx.Response(
            200,
            json={"uri": f"at://did:plc:test/app.bsky.feed.post/{rkey}", "cid": "cid-new"},
        )

    registry = Registry()
    register(
        registry,
        {
            "access_token": "token",
            "repo": "did:plc:test",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
        },
    )
    create = ActionInvocation(
        kind="bluesky.mirror_telegram_message",
        args={
            "update": {
                "update_id": 10,
                "message": {
                    "message_id": 7,
                    "date": 100,
                    "chat": {"id": -9},
                    "text": "hello https://example.org/a",
                },
            }
        },
    )
    edit = ActionInvocation(
        kind="bluesky.mirror_telegram_message",
        args={
            "update": {
                "update_id": 11,
                "edited_message": {
                    "message_id": 7,
                    "date": 100,
                    "edit_date": 101,
                    "chat": {"id": -9},
                    "text": "edited https://example.org/b",
                },
            }
        },
    )

    created = registry.action_executors["bluesky.mirror_telegram_message"](create, object())
    updated = registry.action_executors["bluesky.mirror_telegram_message"](edit, object())

    assert created.code == "bluesky.post.created"
    assert updated.code == "bluesky.post.updated"
    assert len(requests) == 2
    assert requests[0]["body"]["rkey"] == requests[1]["body"]["rkey"]  # type: ignore[index]
    assert requests[0]["body"]["record"]["createdAt"] == requests[1]["body"]["record"]["createdAt"]  # type: ignore[index]


def test_bluesky_link_facets_use_utf8_byte_offsets() -> None:
    text = "ä https://example.org/test"
    facet = _link_facets(text)[0]
    assert facet["index"] == {"byteStart": 3, "byteEnd": len(text.encode("utf-8"))}


def test_bluesky_can_authenticate_with_app_password() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/com.atproto.server.createSession"):
            assert json.loads(request.read()) == {"identifier": "me.example", "password": "app-pass"}
            return httpx.Response(200, json={"accessJwt": "jwt", "did": "did:plc:me"})
        assert request.headers["authorization"] == "Bearer jwt"
        body = json.loads(request.read())
        return httpx.Response(
            200,
            json={"uri": f"at://did:plc:me/app.bsky.feed.post/{body.get('rkey', 'new')}", "cid": "c1"},
        )

    registry = Registry()
    register(
        registry,
        {
            "identifier": "me.example",
            "app_password": "app-pass",
            "http_transport": httpx.MockTransport(handler),
        },
    )
    result = registry.action_executors["bluesky.create_post"](
        ActionInvocation(kind="bluesky.create_post", args={"text": "hi", "rkey": "test"}),
        object(),
    )
    assert result.code == "bluesky.post.created"
    assert seen == [
        "/xrpc/com.atproto.server.createSession",
        "/xrpc/com.atproto.repo.createRecord",
    ]



def test_bluesky_rate_limit_error_is_not_swallowed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "30"}, json={"error": "RateLimitExceeded"})

    registry = Registry()
    register(
        registry,
        {
            "access_token": "token",
            "repo": "did:plc:test",
            "http_transport": httpx.MockTransport(handler),
        },
    )

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        registry.action_executors["bluesky.create_post"](
            ActionInvocation(kind="bluesky.create_post", args={"text": "rate limited"}),
            object(),
        )

    assert excinfo.value.response.status_code == 429
    assert excinfo.value.response.headers["Retry-After"] == "30"
