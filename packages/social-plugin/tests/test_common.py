from __future__ import annotations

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
