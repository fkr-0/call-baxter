from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from call_baxter.config import RuntimeFileConfig
from call_baxter.plugins.home_control import HomeControlAction
from call_baxter.runtime import build_runtime


REPO_ROOT = Path(__file__).resolve().parents[3]
RULES_DIR = REPO_ROOT / "infra" / "rules.d"


def _runtime(tmp_path: Path):
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        "\n".join(
            [
                "plugins:",
                "  - module: call_baxter.plugins.telegram",
                "    config:",
                "      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi",
                "      event_source: telegram",
                "  - module: call_baxter.plugins.home_control",
                "    config:",
                "      allowed_user_ids: '42'",
                "      gateway_url: http://gateway.test",
                "      gateway_token: gateway-secret",
                f"      confirmation_db: {tmp_path / 'confirmations.db'}",
                "      available_scenes: evening,bright",
                f"rules_dir: {RULES_DIR}",
                "schedules: []",
            ]
        ),
        encoding="utf-8",
    )
    return build_runtime(
        RuntimeFileConfig.load(config_path),
        database_url=tmp_path / "runtime.db",
    )


def _message_update(text: str) -> dict[str, object]:
    return {
        "update_id": 1001,
        "message": {
            "message_id": 11,
            "date": 1710000000,
            "text": text,
            "chat": {"id": 123, "type": "private"},
            "from": {
                "id": 42,
                "is_bot": False,
                "first_name": "Alice",
            },
        },
    }


def _callback_update(data: str) -> dict[str, object]:
    return {
        "update_id": 1002,
        "callback_query": {
            "id": "callback-1",
            "data": data,
            "from": {
                "id": 42,
                "is_bot": False,
                "first_name": "Alice",
            },
            "message": {
                "message_id": 12,
                "date": 1710000001,
                "text": "Home controls",
                "chat": {"id": 123, "type": "private"},
                "from": {
                    "id": 999,
                    "is_bot": True,
                    "first_name": "Control Bot",
                },
            },
        },
    }


def test_message_rule_executes_gateway_and_sends_quick_actions(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)

    with patch.object(
        HomeControlAction,
        "_call_gateway",
        return_value={"ok": True, "operation": "status", "message": "accepted"},
    ) as gateway:
        result = runtime.run_ingress("telegram.update", _message_update("/status"))

    gateway.assert_called_once_with("status")
    assert result.matched_rule_ids == ["home-control-message"]
    send_action = runtime.list_actions(kind="telegram.send_message")[0]
    assert send_action["status"] == "ok"
    assert send_action["args"]["reply_markup"]["inline_keyboard"][0][0] == {
        "text": "💡 On",
        "callback_data": "cmd:lights_on",
    }
    assert send_action["result"]["outputs"]["payload"]["reply_markup"] == send_action[
        "args"
    ]["reply_markup"]


def test_callback_rule_answers_and_does_not_reprocess_parent_bot_message(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)

    with patch.object(
        HomeControlAction,
        "_call_gateway",
        return_value={"ok": True, "operation": "lights_off", "message": "accepted"},
    ) as gateway:
        result = runtime.run_ingress(
            "telegram.update",
            _callback_update("cmd:lights_off"),
        )

    gateway.assert_called_once_with("lights_off")
    assert result.matched_rule_ids == ["home-control-callback"]
    assert runtime.list_actions(kind="home_control.handle_message") == []
    assert len(runtime.list_actions(kind="home_control.handle_callback")) == 1
    answer_action = runtime.list_actions(kind="telegram.answer_callback_query")[0]
    assert answer_action["args"]["text"] == "lights_off: accepted"
    send_action = runtime.list_actions(kind="telegram.send_message")[0]
    assert send_action["args"]["chat_id"] == 123
    assert send_action["args"]["reply_markup"]["inline_keyboard"][0][1] == {
        "text": "🌙 Off",
        "callback_data": "cmd:lights_off",
    }
