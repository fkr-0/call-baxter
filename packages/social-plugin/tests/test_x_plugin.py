from __future__ import annotations

import json

import httpx
import pytest
from call_baxter.models import ActionInvocation
from call_baxter.registry import Registry

from cb_social_plugin.common import SocialMirrorStateStore
from cb_social_plugin.x_plugin import XMirrorRecoveryRequired, register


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


def test_x_mirror_ignores_edits_by_default(tmp_path) -> None:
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
        },
    )
    base = {"message_id": 2, "date": 10, "chat": {"id": 1}}
    created = registry.action_executors["x.mirror_telegram_message"](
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
    assert created.code == "x.post.created"
    assert ignored.code == "x.skipped"
    assert ignored.outputs["reason"] == "edit_unsupported"
    assert calls == [("POST", "/2/tweets")]


def test_x_native_edit_policy_edits_in_place(tmp_path) -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        body = json.loads(request.read())
        if body.get("edit_options"):
            assert body == {
                "text": "second",
                "edit_options": {"previous_post_id": "88"},
            }
            return httpx.Response(
                201,
                json={
                    "data": {
                        "id": "89",
                        "text": "second",
                        "edit_history_tweet_ids": ["88", "89"],
                    }
                },
            )
        return httpx.Response(201, json={"data": {"id": "88", "text": "first"}})

    registry = Registry()
    register(
        registry,
        {
            "access_token": "x-token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
            "edit_policy": "native",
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


<<<<<<< HEAD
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
=======
def test_x_replace_edit_policy_deletes_then_reposts(tmp_path) -> None:
>>>>>>> 8129ea4 (feat(social): harden publishing plugin integration)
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
<<<<<<< HEAD
    assert calls == [("POST", "/2/tweets"), ("DELETE", "/2/tweets/88"), ("POST", "/2/tweets")]
=======
    assert replaced.outputs["replaced_remote_id"] == "88"
    assert calls == [("POST", "/2/tweets"), ("DELETE", "/2/tweets/88"), ("POST", "/2/tweets")]


def test_x_mirror_without_state_preserves_legacy_create_behavior() -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        return httpx.Response(201, json={"data": {"id": "88"}})

    registry = Registry()
    register(
        registry,
        {"access_token": "x-token", "http_transport": httpx.MockTransport(handler)},
    )
    result = registry.action_executors["x.mirror_telegram_message"](
        ActionInvocation(
            kind="x.mirror_telegram_message",
            args={
                "message": {
                    "message_id": 2,
                    "date": 10,
                    "chat": {"id": 1},
                    "text": "first",
                }
            },
        ),
        object(),
    )
    assert result.code == "x.post.created"
    assert result.outputs["remote_id"] == "88"
    assert posts == 1


def test_x_native_update_action_uses_edit_options() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert json.loads(request.read()) == {
            "text": "fixed",
            "edit_options": {"previous_post_id": "88"},
        }
        return httpx.Response(
            201,
            json={
                "data": {
                    "id": "89",
                    "text": "fixed",
                    "edit_history_tweet_ids": ["88", "89"],
                }
            },
        )

    registry = Registry()
    register(registry, {"access_token": "x-token", "http_transport": httpx.MockTransport(handler)})
    result = registry.action_executors["x.update_post"](
        ActionInvocation(kind="x.update_post", args={"post_id": "88", "text": "fixed"}),
        object(),
    )
    assert result.code == "x.post.updated"
    assert result.outputs["post_id"] == "89"
    assert result.outputs["edit_history_post_ids"] == ["88", "89"]


def test_x_crash_after_remote_create_recovers_durable_receipt_without_second_post(
    tmp_path, monkeypatch
) -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.method == "POST" and request.url.path == "/2/tweets":
            posts += 1
            return httpx.Response(201, json={"data": {"id": "88", "text": "first"}})
        raise AssertionError(f"unexpected request during durable-receipt recovery: {request}")

    registry = Registry()
    state_path = str(tmp_path / "social.db")
    register(
        registry,
        {
            "access_token": "x-token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": state_path,
        },
    )
    action = ActionInvocation(
        kind="x.mirror_telegram_message",
        args={
            "update": {
                "update_id": 1,
                "message": {
                    "message_id": 2,
                    "date": 10,
                    "chat": {"id": 1},
                    "text": "first",
                },
            }
        },
    )

    original = SocialMirrorStateStore.put_mapping
    failed = False

    def crash_once(self, provider, source_key, outcome, source_version):
        nonlocal failed
        if provider == "x" and not failed:
            failed = True
            raise RuntimeError("simulated crash after remote create")
        return original(self, provider, source_key, outcome, source_version)

    monkeypatch.setattr(SocialMirrorStateStore, "put_mapping", crash_once)
    with pytest.raises(RuntimeError, match="simulated crash"):
        registry.action_executors["x.mirror_telegram_message"](action, object())
    monkeypatch.setattr(SocialMirrorStateStore, "put_mapping", original)

    recovered = registry.action_executors["x.mirror_telegram_message"](action, object())
    assert recovered.code == "x.post.recovered"
    assert recovered.outputs["recovery"] == "durable_receipt"
    assert recovered.outputs["remote_id"] == "88"
    assert posts == 1


def test_x_ambiguous_timeout_reconciles_timeline_without_second_post(tmp_path) -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.method == "POST" and request.url.path == "/2/tweets":
            posts += 1
            raise httpx.ReadTimeout("response lost after possible remote commit", request=request)
        if request.url.path == "/2/users/me":
            return httpx.Response(200, json={"data": {"id": "7"}})
        if request.url.path == "/2/users/7/tweets":
            return httpx.Response(
                200,
                json={"data": [{"id": "88", "text": "first", "edit_history_tweet_ids": ["88"]}]},
            )
        raise AssertionError(f"unexpected request: {request}")

    registry = Registry()
    register(
        registry,
        {
            "access_token": "x-token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
        },
    )
    action = ActionInvocation(
        kind="x.mirror_telegram_message",
        args={
            "update": {
                "update_id": 1,
                "message": {
                    "message_id": 2,
                    "date": 10,
                    "chat": {"id": 1},
                    "text": "first",
                },
            }
        },
    )
    with pytest.raises(httpx.ReadTimeout):
        registry.action_executors["x.mirror_telegram_message"](action, object())

    recovered = registry.action_executors["x.mirror_telegram_message"](action, object())
    assert recovered.code == "x.post.recovered"
    assert recovered.outputs["recovery"] == "timeline_reconciliation"
    assert recovered.outputs["remote_id"] == "88"
    assert posts == 1


def test_x_ambiguous_timeout_fails_closed_when_reconciliation_is_not_unique(tmp_path) -> None:
    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.method == "POST" and request.url.path == "/2/tweets":
            posts += 1
            raise httpx.ReadTimeout("ambiguous", request=request)
        if request.url.path == "/2/users/me":
            return httpx.Response(200, json={"data": {"id": "7"}})
        if request.url.path == "/2/users/7/tweets":
            return httpx.Response(200, json={"data": []})
        raise AssertionError(f"unexpected request: {request}")

    registry = Registry()
    register(
        registry,
        {
            "access_token": "x-token",
            "http_transport": httpx.MockTransport(handler),
            "state_db_path": str(tmp_path / "social.db"),
        },
    )
    action = ActionInvocation(
        kind="x.mirror_telegram_message",
        args={
            "update": {
                "update_id": 1,
                "message": {
                    "message_id": 2,
                    "date": 10,
                    "chat": {"id": 1},
                    "text": "first",
                },
            }
        },
    )
    with pytest.raises(httpx.ReadTimeout):
        registry.action_executors["x.mirror_telegram_message"](action, object())
    with pytest.raises(XMirrorRecoveryRequired, match="refusing another POST"):
        registry.action_executors["x.mirror_telegram_message"](action, object())
    assert posts == 1


def test_x_rate_limit_error_is_not_swallowed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "60"}, json={"title": "Too Many Requests"})

    registry = Registry()
    register(
        registry,
        {"access_token": "x-token", "http_transport": httpx.MockTransport(handler)},
    )

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        registry.action_executors["x.create_post"](
            ActionInvocation(kind="x.create_post", args={"text": "rate limited"}),
            object(),
        )

    assert excinfo.value.response.status_code == 429
    assert excinfo.value.response.headers["Retry-After"] == "60"
>>>>>>> 8129ea4 (feat(social): harden publishing plugin integration)
