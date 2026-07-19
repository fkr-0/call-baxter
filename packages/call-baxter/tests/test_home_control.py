import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest

from call_baxter.models import ActionInvocation
from call_baxter.plugins.home_control import (
    _ACTION_INSTANCE_KEY,
    _MAX_GATEWAY_RESPONSE_BYTES,
    ConfirmationStore,
    HomeControlAction,
    parse_command,
    register,
)
from call_baxter.registry import Registry


class TestParseCommand:
    def test_status(self):
        assert parse_command("/status") == "status"

    def test_lights_on(self):
        assert parse_command("/lights on") == "lights_on"

    def test_lights_off(self):
        assert parse_command("/lights off") == "lights_off"

    def test_scene_valid(self):
        assert parse_command("/scene evening") == "scene:evening"
        assert parse_command("/scene night_mode") == "scene:night_mode"
        assert parse_command("/scene day-bright") == "scene:day-bright"

    def test_scene_invalid_chars(self):
        assert parse_command("/scene ../etc") is None
        assert parse_command("/scene foo bar") is None
        assert parse_command("/scene ") is None

    def test_scene_rejects_callback_data_over_telegram_limit(self):
        assert parse_command(f"/scene {'a' * 55}") is None

    def test_restart_ha(self):
        assert parse_command("/restart-ha") == "restart_ha"

    def test_reboot_router(self):
        assert parse_command("/reboot-router") == "reboot_router"

    def test_rejects_unknown(self):
        assert parse_command("/service light.turn_on") is None
        assert parse_command("hello") is None
        assert parse_command("") is None

    def test_normalizes_whitespace(self):
        assert parse_command("  /lights   on  ") == "lights_on"


class TestConfirmationStore:
    def setup_method(self):
        self.store = ConfirmationStore(":memory:", ttl_seconds=5)

    def teardown_method(self):
        self.store.close()

    def test_create_and_consume(self):
        token = self.store.create(user_id=123, operation="restart_ha")
        assert token is not None
        assert token.startswith("hc:")
        assert len(token) >= 27
        assert len(f"cancel:{token}".encode("utf-8")) <= 64
        result = self.store.consume(token, user_id=123)
        assert result == "restart_ha"

    def test_single_use(self):
        token = self.store.create(user_id=123, operation="restart_ha")
        self.store.consume(token, user_id=123)
        assert self.store.consume(token, user_id=123) is None

    def test_concurrent_consumption_is_thread_safe_and_single_use(self):
        token = self.store.create(user_id=123, operation="restart_ha")

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(
                executor.map(
                    lambda _index: self.store.consume(token, user_id=123),
                    range(4),
                )
            )

        assert results.count("restart_ha") == 1
        assert results.count(None) == 3

    def test_concurrent_consumption_across_connections_is_single_use(
        self, tmp_path: Path
    ) -> None:
        store_a = ConfirmationStore(str(tmp_path / "confirmations.db"), ttl_seconds=5)
        store_b = ConfirmationStore(str(tmp_path / "confirmations.db"), ttl_seconds=5)
        try:
            for _ in range(50):
                token = store_a.create(user_id=123, operation="restart_ha")
                barrier = Barrier(2)

                def consume(store: ConfirmationStore) -> str | None:
                    barrier.wait()
                    return store.consume(token, user_id=123)

                with ThreadPoolExecutor(max_workers=2) as executor:
                    results = list(executor.map(consume, (store_a, store_b)))

                assert results.count("restart_ha") == 1
                assert results.count(None) == 1
        finally:
            store_a.close()
            store_b.close()

    def test_file_store_enables_wal_and_busy_timeout(self, tmp_path: Path) -> None:
        store = ConfirmationStore(str(tmp_path / "confirmations.db"), ttl_seconds=5)
        try:
            assert store._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 5000
        finally:
            store.close()

    def test_rejects_wrong_user(self):
        token = self.store.create(user_id=123, operation="restart_ha")
        assert self.store.consume(token, user_id=456) is None

    def test_expires(self):
        store = ConfirmationStore(":memory:", ttl_seconds=0)
        try:
            token = store.create(user_id=123, operation="reboot_router")
            time.sleep(0.01)
            assert store.consume(token, user_id=123) is None
        finally:
            store.close()

    def test_replay_rejected(self):
        token = self.store.create(user_id=123, operation="restart_ha")
        self.store.consume(token, user_id=123)
        assert self.store.consume(token, user_id=123) is None


class TestHomeControlAction:
    def setup_method(self):
        self.action = HomeControlAction(
            allowed_user_ids={100, 200},
            allowed_chat_ids={-1001},
            gateway_url="http://192.168.128.1:8177",
            gateway_token="gw-secret",
            confirmation_db=":memory:",
            confirmation_ttl=120,
            available_scenes=["evening", "bright"],
        )

    def teardown_method(self):
        self.action.close()

    def test_rejects_unauthorized_user(self):
        reply = self.action.handle_message(user_id=999, chat_id=500, text="/status")
        assert reply is not None
        assert reply["text"]
        assert "not authorized" in reply["text"].lower() or "denied" in reply["text"].lower()

    def test_accepts_allowed_user(self):
        with patch.object(self.action, "_call_gateway", return_value={"ok": True, "operation": "status", "states": {}}):
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/status")
        assert reply is not None
        assert "error" not in reply.get("text", "").lower()

    def test_accepts_allowed_chat(self):
        with patch.object(self.action, "_call_gateway", return_value={"ok": True, "operation": "lights_on", "message": "accepted"}):
            reply = self.action.handle_message(user_id=999, chat_id=-1001, text="/lights on")
        assert reply is not None
        assert "denied" not in reply.get("text", "").lower()

    def test_unknown_command_shows_help(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/foo")
        assert reply is not None
        assert "available" in reply["text"].lower() or "/status" in reply["text"]
        assert reply["inline_keyboard"][0][0]["callback_data"] == "cmd:lights_on"

    def test_lights_calls_gateway(self):
        with patch.object(self.action, "_call_gateway", return_value={"ok": True, "operation": "lights_off", "message": "accepted"}) as mock_gw:
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/lights off")
        mock_gw.assert_called_once_with("lights_off")
        assert "accepted" in reply["text"].lower() or "lights_off" in reply["text"].lower()
        assert reply["inline_keyboard"][0][2]["callback_data"] == "cmd:status"

    def test_scene_rejects_unconfigured(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/scene unknown")
        assert reply is not None
        assert "unknown" in reply["text"].lower() or "available" in reply["text"].lower()

    def test_scene_calls_gateway(self):
        with patch.object(self.action, "_call_gateway", return_value={"ok": True, "operation": "scene:evening", "message": "accepted"}) as mock_gw:
            self.action.handle_message(user_id=100, chat_id=500, text="/scene evening")
        mock_gw.assert_called_once_with("scene:evening")

    def test_destructive_creates_confirmation(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/restart-ha")
        assert reply is not None
        assert "inline_keyboard" in reply

    def test_callback_confirms_and_executes(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/restart-ha")
        token = reply["inline_keyboard"][0][0]["callback_data"]
        with patch.object(self.action, "_call_gateway", return_value={"ok": True, "operation": "restart_ha", "message": "accepted"}) as mock_gw:
            cb_reply = self.action.handle_callback(
                user_id=100,
                chat_id=500,
                callback_data=token,
            )
        mock_gw.assert_called_once_with("restart_ha")
        assert cb_reply is not None
        assert "accepted" in cb_reply["text"].lower() or "restart" in cb_reply["text"].lower()
        assert "inline_keyboard" in cb_reply

    def test_callback_rejects_wrong_user(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/restart-ha")
        token = reply["inline_keyboard"][0][0]["callback_data"]
        cb_reply = self.action.handle_callback(
            user_id=200,
            chat_id=500,
            callback_data=token,
        )
        assert "denied" in cb_reply["text"].lower() or "expired" in cb_reply["text"].lower()

    def test_callback_cancel(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/reboot-router")
        cancel_data = reply["inline_keyboard"][0][1]["callback_data"]
        cb_reply = self.action.handle_callback(
            user_id=100,
            chat_id=500,
            callback_data=cancel_data,
        )
        assert "cancel" in cb_reply["text"].lower()

        replay = self.action.handle_callback(
            user_id=100,
            chat_id=500,
            callback_data=cancel_data.removeprefix("cancel:"),
        )
        assert "expired" in replay["text"].lower() or "denied" in replay["text"].lower()

    def test_callback_rejects_unauthorized_quick_action(self):
        with patch.object(self.action, "_call_gateway") as mock_gateway:
            reply = self.action.handle_callback(
                user_id=999,
                chat_id=500,
                callback_data="cmd:lights_on",
            )

        mock_gateway.assert_not_called()
        assert "denied" in reply["text"].lower()

    def test_callback_accepts_allowed_chat_quick_action(self):
        with patch.object(
            self.action,
            "_call_gateway",
            return_value={"ok": True, "operation": "lights_on", "message": "accepted"},
        ) as mock_gateway:
            reply = self.action.handle_callback(
                user_id=999,
                chat_id=-1001,
                callback_data="cmd:lights_on",
            )

        mock_gateway.assert_called_once_with("lights_on")
        assert "accepted" in reply["text"].lower()
        assert "inline_keyboard" in reply

    def test_callback_rejects_forged_operation_before_gateway(self):
        with patch.object(self.action, "_call_gateway") as mock_gateway:
            reply = self.action.handle_callback(
                user_id=100,
                chat_id=500,
                callback_data="cmd:service:arbitrary",
            )

        mock_gateway.assert_not_called()
        assert "unsupported" in reply["text"].lower()

    def test_callback_scene_button_uses_configured_scene(self):
        with patch.object(
            self.action,
            "_call_gateway",
            return_value={"ok": True, "operation": "scene:evening", "message": "accepted"},
        ) as mock_gateway:
            reply = self.action.handle_callback(
                user_id=100,
                chat_id=500,
                callback_data="cmd:scene:evening",
            )

        mock_gateway.assert_called_once_with("scene:evening")
        assert "accepted" in reply["text"].lower()

    def test_invalid_configured_scene_is_rejected(self):
        with pytest.raises(ValueError, match="invalid home-control scene"):
            HomeControlAction(
                allowed_user_ids={100},
                allowed_chat_ids=set(),
                gateway_url="http://gateway.test",
                gateway_token="secret",
                confirmation_db=":memory:",
                available_scenes=["not valid"],
            )

    @pytest.mark.parametrize(
        ("gateway_url", "gateway_token", "confirmation_ttl", "message"),
        [
            ("file:///tmp/gateway", "secret", 120, "absolute HTTP"),
            ("gateway.test", "secret", 120, "absolute HTTP"),
            ("http://user:password@gateway.test", "secret", 120, "absolute HTTP"),
            ("http://gateway.test?mode=unsafe", "secret", 120, "absolute HTTP"),
            ("http://gateway.test#fragment", "secret", 120, "absolute HTTP"),
            ("http://gateway.test", "", 120, "must not be empty"),
            ("http://gateway.test", "secret", 0, "greater than zero"),
        ],
    )
    def test_rejects_unsafe_gateway_or_confirmation_configuration(
        self,
        gateway_url,
        gateway_token,
        confirmation_ttl,
        message,
    ):
        with pytest.raises(ValueError, match=message):
            HomeControlAction(
                allowed_user_ids={100},
                allowed_chat_ids=set(),
                gateway_url=gateway_url,
                gateway_token=gateway_token,
                confirmation_db=":memory:",
                confirmation_ttl=confirmation_ttl,
            )

    def test_gateway_failure_returns_error(self):
        with patch.object(self.action, "_call_gateway", side_effect=Exception("connection refused")):
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/lights on")
        assert "error" in reply["text"].lower() or "unavailable" in reply["text"].lower()

    def test_malformed_gateway_response_returns_safe_error(self):
        with patch.object(self.action, "_call_gateway", return_value=["not", "an", "object"]):
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/status")
        assert "unavailable" in reply["text"].lower()

    def test_gateway_http_response_is_bounded_and_must_be_an_object(self):
        class Response:
            def __init__(self, payload: bytes) -> None:
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return None

            def read(self, limit: int) -> bytes:
                return self.payload[:limit]

        with patch(
            "call_baxter.plugins.home_control.urlopen",
            return_value=Response(b'{"ok":true,"message":"accepted"}'),
        ):
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/status")
        assert "accepted" in reply["text"]

        with patch(
            "call_baxter.plugins.home_control.urlopen",
            return_value=Response(b"x" * (_MAX_GATEWAY_RESPONSE_BYTES + 1)),
        ):
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/status")
        assert "unavailable" in reply["text"].lower()

        with patch(
            "call_baxter.plugins.home_control.urlopen",
            return_value=Response(b"[]"),
        ):
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/status")
        assert "unavailable" in reply["text"].lower()


def test_register_requires_gateway_configuration() -> None:
    with pytest.raises(ValueError, match="gateway_url, gateway_token"):
        register(Registry(), {})


def test_registered_actions_keep_config_isolated_and_emit_markup(tmp_path) -> None:
    registry_a = Registry()
    registry_b = Registry()
    register(
        registry_a,
        {
            "allowed_user_ids": "100",
            "gateway_url": "http://gateway-a.test",
            "gateway_token": "a",
            "confirmation_db": str(tmp_path / "a.db"),
            "available_scenes": "evening",
        },
    )
    register(
        registry_b,
        {
            "allowed_user_ids": "200",
            "gateway_url": "http://gateway-b.test",
            "gateway_token": "b",
            "confirmation_db": str(tmp_path / "b.db"),
        },
    )
    executor_a = registry_a.action_executors["home_control.handle_callback"]
    executor_b = registry_b.action_executors["home_control.handle_callback"]

    try:
        with patch.object(
            HomeControlAction,
            "_call_gateway",
            return_value={"ok": True, "message": "accepted"},
        ):
            allowed = executor_a(
                ActionInvocation(
                    kind="home_control.handle_callback",
                    args={
                        "callback_query_id": "cb-a",
                        "data": "cmd:status",
                        "chat_id": 500,
                        "from_user_id": 100,
                    },
                ),
                object(),
            )
            denied = executor_b(
                ActionInvocation(
                    kind="home_control.handle_callback",
                    args={
                        "callback_query_id": "cb-b",
                        "data": "cmd:status",
                        "chat_id": 500,
                        "from_user_id": 100,
                    },
                ),
                object(),
            )

        assert allowed.outputs["reply_markup"]["inline_keyboard"]
        assert "denied" in denied.outputs["text"].lower()
    finally:
        for executor in (executor_a, executor_b):
            plugin_config = executor.args[0]
            plugin_config[_ACTION_INSTANCE_KEY].close()


def test_registered_callback_action_emits_telegram_safe_text_lengths(tmp_path) -> None:
    registry = Registry()
    register(
        registry,
        {
            "allowed_user_ids": "100",
            "gateway_url": "http://gateway.test",
            "gateway_token": "secret",
            "confirmation_db": str(tmp_path / "confirmations.db"),
        },
    )
    executor = registry.action_executors["home_control.handle_callback"]

    try:
        with patch.object(
            HomeControlAction,
            "_call_gateway",
            return_value={"ok": True, "message": "x" * 5000},
        ):
            result = executor(
                ActionInvocation(
                    kind="home_control.handle_callback",
                    args={
                        "callback_query_id": "cb-long",
                        "data": "cmd:status",
                        "chat_id": 500,
                        "from_user_id": 100,
                    },
                ),
                object(),
            )

        assert len(result.outputs["text"]) == 4096
        assert result.outputs["text"].endswith("…")
        assert len(result.outputs["callback_text"]) == 200
        assert result.outputs["callback_text"].endswith("…")
    finally:
        plugin_config = executor.args[0]
        plugin_config[_ACTION_INSTANCE_KEY].close()
