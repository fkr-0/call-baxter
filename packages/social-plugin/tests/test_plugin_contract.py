from __future__ import annotations

import inspect
from importlib.metadata import entry_points

from call_baxter.models import ActionInvocation, ActionResult
from call_baxter.registry import Registry

from cb_social_plugin.bluesky import register as register_bluesky
from cb_social_plugin.mastodon import register as register_mastodon
from cb_social_plugin.x_plugin import register as register_x


class DummyRuntime:
    pass


def test_provider_plugins_register_native_and_mirror_actions() -> None:
    registry = Registry()
    register_bluesky(registry, {})
    register_mastodon(registry, {})
    register_x(registry, {})

    expected = {
        "bluesky.create_post",
        "bluesky.update_post",
        "bluesky.delete_post",
        "bluesky.upload_blob",
        "bluesky.mirror_telegram_message",
        "bluesky.flush_due_media_groups",
        "mastodon.create_post",
        "mastodon.update_post",
        "mastodon.delete_post",
        "mastodon.upload_media",
        "mastodon.mirror_telegram_message",
        "mastodon.flush_due_media_groups",
        "x.create_post",
        "x.update_post",
        "x.delete_post",
        "x.upload_media",
        "x.mirror_telegram_message",
        "x.flush_due_media_groups",
    }
    assert expected <= set(registry.action_definitions)
    assert expected <= set(registry.action_executors)


def test_empty_mirror_returns_core_action_result() -> None:
    registry = Registry()
    register_x(registry, {})
    result = registry.action_executors["x.mirror_telegram_message"](
        ActionInvocation(
            kind="x.mirror_telegram_message",
            args={"message": {"message_id": 1, "text": ""}},
        ),
        DummyRuntime(),
    )
    assert isinstance(result, ActionResult)
    assert result.code == "x.skipped"
    assert result.outputs == {"reason": "empty_message"}


def test_required_hashtag_filter_is_shared() -> None:
    registry = Registry()
    register_mastodon(registry, {"required_hashtag": "#publish"})
    result = registry.action_executors["mastodon.mirror_telegram_message"](
        ActionInvocation(
            kind="mastodon.mirror_telegram_message",
            args={"message": {"message_id": 2, "text": "Not yet #draft"}},
        ),
        DummyRuntime(),
    )
    assert result.code == "mastodon.skipped"
    assert result.outputs["reason"] == "required_hashtag_missing"


def test_installed_entry_points_export_two_argument_register_contract() -> None:
    installed = {
        item.name: item
        for item in entry_points(group="call_baxter.plugins")
        if item.name in {"bluesky", "mastodon", "x"}
    }

    assert set(installed) == {"bluesky", "mastodon", "x"}
    for name, item in installed.items():
        register = item.load()
        assert callable(register), name
        assert list(inspect.signature(register).parameters)[:2] == ["registry", "config"]
