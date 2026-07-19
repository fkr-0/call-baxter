import time
from unittest.mock import MagicMock, patch

import pytest

from call_baxter.plugins.home_control import (
    ConfirmationStore,
    HomeControlAction,
    parse_command,
)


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

    def test_create_and_consume(self):
        token = self.store.create(user_id=123, operation="restart_ha")
        assert token is not None
        result = self.store.consume(token, user_id=123)
        assert result == "restart_ha"

    def test_single_use(self):
        token = self.store.create(user_id=123, operation="restart_ha")
        self.store.consume(token, user_id=123)
        assert self.store.consume(token, user_id=123) is None

    def test_rejects_wrong_user(self):
        token = self.store.create(user_id=123, operation="restart_ha")
        assert self.store.consume(token, user_id=456) is None

    def test_expires(self):
        store = ConfirmationStore(":memory:", ttl_seconds=0)
        token = store.create(user_id=123, operation="reboot_router")
        time.sleep(0.01)
        assert store.consume(token, user_id=123) is None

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

    def test_lights_calls_gateway(self):
        with patch.object(self.action, "_call_gateway", return_value={"ok": True, "operation": "lights_off", "message": "accepted"}) as mock_gw:
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/lights off")
        mock_gw.assert_called_once_with("lights_off")
        assert "accepted" in reply["text"].lower() or "lights_off" in reply["text"].lower()

    def test_scene_rejects_unconfigured(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/scene unknown")
        assert reply is not None
        assert "unknown" in reply["text"].lower() or "available" in reply["text"].lower()

    def test_scene_calls_gateway(self):
        with patch.object(self.action, "_call_gateway", return_value={"ok": True, "operation": "scene:evening", "message": "accepted"}) as mock_gw:
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/scene evening")
        mock_gw.assert_called_once_with("scene:evening")

    def test_destructive_creates_confirmation(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/restart-ha")
        assert reply is not None
        assert "inline_keyboard" in reply

    def test_callback_confirms_and_executes(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/restart-ha")
        token = reply["inline_keyboard"][0][0]["callback_data"]
        with patch.object(self.action, "_call_gateway", return_value={"ok": True, "operation": "restart_ha", "message": "accepted"}) as mock_gw:
            cb_reply = self.action.handle_callback(user_id=100, callback_data=token)
        mock_gw.assert_called_once_with("restart_ha")
        assert cb_reply is not None
        assert "accepted" in cb_reply["text"].lower() or "restart" in cb_reply["text"].lower()

    def test_callback_rejects_wrong_user(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/restart-ha")
        token = reply["inline_keyboard"][0][0]["callback_data"]
        cb_reply = self.action.handle_callback(user_id=200, callback_data=token)
        assert "denied" in cb_reply["text"].lower() or "expired" in cb_reply["text"].lower()

    def test_callback_cancel(self):
        reply = self.action.handle_message(user_id=100, chat_id=500, text="/reboot-router")
        cancel_data = reply["inline_keyboard"][0][1]["callback_data"]
        cb_reply = self.action.handle_callback(user_id=100, callback_data=cancel_data)
        assert "cancel" in cb_reply["text"].lower()

    def test_gateway_failure_returns_error(self):
        with patch.object(self.action, "_call_gateway", side_effect=Exception("connection refused")):
            reply = self.action.handle_message(user_id=100, chat_id=500, text="/lights on")
        assert "error" in reply["text"].lower() or "unavailable" in reply["text"].lower()
