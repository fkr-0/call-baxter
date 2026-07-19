"""Telegram home-control plugin: strict command allowlist with confirmation gates."""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
from threading import RLock
import time
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult
from ..registry import Registry

plugin = PluginBuilder("home_control")
logger = logging.getLogger(__name__)

DESTRUCTIVE_OPS = frozenset({"restart_ha", "reboot_router"})
DIRECT_OPS = frozenset({"status", "lights_on", "lights_off"})
_ACTION_INSTANCE_KEY = "_home_control_action_instance"
_MAX_GATEWAY_RESPONSE_BYTES = 64 * 1024
_MAX_TELEGRAM_MESSAGE_CHARS = 4096
_MAX_TELEGRAM_CALLBACK_ANSWER_CHARS = 200


def _valid_scene_name(scene: str) -> bool:
    callback_data = f"cmd:scene:{scene}"
    return (
        bool(scene)
        and all(character.isalnum() or character in "_-" for character in scene)
        and len(callback_data.encode("utf-8")) <= 64
    )


def _truncate_text(text: str, maximum: int) -> str:
    if len(text) <= maximum:
        return text
    return f"{text[: maximum - 1]}…"


def parse_command(text: str) -> str | None:
    normalized = " ".join(text.strip().split())
    fixed = {
        "/status": "status",
        "/lights on": "lights_on",
        "/lights off": "lights_off",
        "/restart-ha": "restart_ha",
        "/reboot-router": "reboot_router",
    }
    if normalized in fixed:
        return fixed[normalized]
    prefix = "/scene "
    if normalized.startswith(prefix):
        scene = normalized[len(prefix):]
        if _valid_scene_name(scene):
            return f"scene:{scene}"
    return None


class ConfirmationStore:
    def __init__(self, db_path: str, *, ttl_seconds: int = 120) -> None:
        self._ttl = ttl_seconds
        self._lock = RLock()
        self._closed = False
        self._conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._enable_wal()
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS confirmations "
            "(token TEXT PRIMARY KEY, user_id INTEGER, operation TEXT, created_at REAL, consumed INTEGER DEFAULT 0)"
        )
        self._conn.commit()

    def _enable_wal(self) -> None:
        for attempt in range(20):
            try:
                self._conn.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).casefold() or attempt == 19:
                    raise
                time.sleep(0.05)

    def create(self, *, user_id: int, operation: str) -> str:
        token = f"hc:{secrets.token_urlsafe(18)}"
        now = time.time()
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute(
                    "DELETE FROM confirmations WHERE consumed = 1 OR created_at < ?",
                    (now - self._ttl,),
                )
                self._conn.execute(
                    "INSERT INTO confirmations (token, user_id, operation, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (token, user_id, operation, now),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return token

    def consume(self, token: str, *, user_id: int) -> str | None:
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT operation, user_id, created_at, consumed "
                    "FROM confirmations WHERE token = ?",
                    (token,),
                ).fetchone()
                if row is None:
                    self._conn.rollback()
                    return None
                operation, stored_user_id, created_at, consumed = row
                if consumed or stored_user_id != user_id:
                    self._conn.rollback()
                    return None
                if (time.time() - created_at) > self._ttl:
                    self._conn.execute("DELETE FROM confirmations WHERE token = ?", (token,))
                    self._conn.commit()
                    return None
                cursor = self._conn.execute(
                    "UPDATE confirmations SET consumed = 1 "
                    "WHERE token = ? AND consumed = 0",
                    (token,),
                )
                if cursor.rowcount != 1:
                    self._conn.rollback()
                    return None
                self._conn.commit()
                return str(operation)
            except Exception:
                self._conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._conn.close()
            self._closed = True

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


class HomeControlAction:
    def __init__(
        self,
        *,
        allowed_user_ids: set[int],
        allowed_chat_ids: set[int],
        gateway_url: str,
        gateway_token: str,
        confirmation_db: str = "/srv/data/home-control.db",
        confirmation_ttl: int = 120,
        available_scenes: list[str] | None = None,
    ) -> None:
        self.allowed_user_ids = allowed_user_ids
        self.allowed_chat_ids = allowed_chat_ids
        parsed_gateway_url = urlparse(gateway_url)
        if (
            parsed_gateway_url.scheme not in {"http", "https"}
            or not parsed_gateway_url.netloc
            or parsed_gateway_url.username is not None
            or parsed_gateway_url.password is not None
            or bool(parsed_gateway_url.query)
            or bool(parsed_gateway_url.fragment)
        ):
            raise ValueError("gateway_url must be an absolute HTTP(S) URL")
        if not gateway_token:
            raise ValueError("gateway_token must not be empty")
        if confirmation_ttl <= 0:
            raise ValueError("confirmation_ttl must be greater than zero")
        self.gateway_url = gateway_url.rstrip("/")
        self.gateway_token = gateway_token
        scenes = list(dict.fromkeys(available_scenes or []))
        invalid_scenes = [scene for scene in scenes if not _valid_scene_name(scene)]
        if invalid_scenes:
            raise ValueError(
                "invalid home-control scene names: " + ", ".join(invalid_scenes)
            )
        self.available_scenes = scenes
        self.confirmations = ConfirmationStore(confirmation_db, ttl_seconds=confirmation_ttl)

    def handle_message(self, *, user_id: int, chat_id: int, text: str) -> dict[str, Any]:
        if not self._is_authorized(user_id, chat_id):
            return {"text": "Access denied."}

        operation = parse_command(text)
        if operation is None:
            return self._with_quick_actions({"text": self._help_text()})

        if operation.startswith("scene:"):
            scene_key = operation.removeprefix("scene:")
            if scene_key not in self.available_scenes:
                return self._with_quick_actions(
                    {"text": f"Unknown scene. Available: {', '.join(self.available_scenes)}"}
                )

        if operation in DESTRUCTIVE_OPS:
            token = self.confirmations.create(user_id=user_id, operation=operation)
            return {
                "text": f"Confirm {operation.replace('_', ' ')}?",
                "inline_keyboard": [[
                    {"text": "✅ Confirm", "callback_data": token},
                    {"text": "❌ Cancel", "callback_data": f"cancel:{token}"},
                ]],
            }

        return self._with_quick_actions(self._execute(operation))

    def handle_callback(
        self,
        *,
        user_id: int,
        chat_id: int,
        callback_data: str,
    ) -> dict[str, Any]:
        if not self._is_authorized(user_id, chat_id):
            return {"text": "Access denied."}

        if callback_data.startswith("cancel:"):
            token = callback_data.removeprefix("cancel:")
            if self.confirmations.consume(token, user_id=user_id) is None:
                return self._with_quick_actions(
                    {"text": "Confirmation expired or denied."}
                )
            return self._with_quick_actions({"text": "Cancelled."})

        if callback_data.startswith("cmd:"):
            operation = callback_data.removeprefix("cmd:")
            if not self._is_allowed_operation(operation):
                return self._with_quick_actions(
                    {"text": "Unsupported home-control action."}
                )
            if operation in DESTRUCTIVE_OPS:
                token = self.confirmations.create(user_id=user_id, operation=operation)
                return {
                    "text": f"Confirm {operation.replace('_', ' ')}?",
                    "inline_keyboard": [[
                        {"text": "✅ Confirm", "callback_data": token},
                        {"text": "❌ Cancel", "callback_data": f"cancel:{token}"},
                    ]],
                }
            return self._with_quick_actions(self._execute(operation))

        if not callback_data.startswith("hc:"):
            return self._with_quick_actions(
                {"text": "Unsupported home-control action."}
            )

        confirmed_operation = self.confirmations.consume(callback_data, user_id=user_id)
        if confirmed_operation is None:
            return self._with_quick_actions(
                {"text": "Confirmation expired or denied."}
            )

        return self._with_quick_actions(self._execute(confirmed_operation))

    def close(self) -> None:
        self.confirmations.close()

    def _is_allowed_operation(self, operation: str) -> bool:
        if operation in DIRECT_OPS or operation in DESTRUCTIVE_OPS:
            return True
        if operation.startswith("scene:"):
            return operation.removeprefix("scene:") in self.available_scenes
        return False

    def _with_quick_actions(self, reply: dict[str, Any]) -> dict[str, Any]:
        reply["inline_keyboard"] = self._quick_actions_keyboard()
        return reply

    def _quick_actions_keyboard(self) -> list[list[dict[str, str]]]:
        rows = [[
            {"text": "💡 On", "callback_data": "cmd:lights_on"},
            {"text": "🌙 Off", "callback_data": "cmd:lights_off"},
            {"text": "📊 Status", "callback_data": "cmd:status"},
        ]]
        if self.available_scenes:
            rows.append(
                [
                    {"text": f"🎬 {scene}", "callback_data": f"cmd:scene:{scene}"}
                    for scene in self.available_scenes[:4]
                ]
            )
        return rows

    def _execute(self, operation: str) -> dict[str, Any]:
        try:
            result = self._call_gateway(operation)
            if not isinstance(result, dict):
                raise ValueError("gateway response must be a JSON object")
        except Exception as exc:
            logger.warning(
                "home-control gateway request failed for %s (%s)",
                operation,
                type(exc).__name__,
            )
            return {"text": f"Gateway unavailable for {operation}."}
        if result.get("ok"):
            msg = result.get("message", "done")
            return {"text": f"{operation}: {msg}"}
        return {"text": f"Gateway error: {result.get('message', 'unknown')}"}

    def _call_gateway(self, operation: str) -> dict[str, Any]:
        data = json.dumps({"operation": operation}).encode()
        request = Request(
            f"{self.gateway_url}/v1/command",
            data=data,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.gateway_token}",
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=10) as response:  # noqa: S310
            payload = response.read(_MAX_GATEWAY_RESPONSE_BYTES + 1)
        if len(payload) > _MAX_GATEWAY_RESPONSE_BYTES:
            raise ValueError("gateway response exceeds the size limit")
        parsed = json.loads(payload)
        if not isinstance(parsed, dict):
            raise ValueError("gateway response must be a JSON object")
        return parsed

    def _is_authorized(self, user_id: int, chat_id: int) -> bool:
        return user_id in self.allowed_user_ids or chat_id in self.allowed_chat_ids

    def _help_text(self) -> str:
        lines = [
            "Available commands:",
            "  /status",
            "  /lights on",
            "  /lights off",
        ]
        if self.available_scenes:
            lines.append(f"  /scene <{'|'.join(self.available_scenes)}>")
        lines.extend(["  /restart-ha", "  /reboot-router"])
        return "\n".join(lines)


def _build_action(config: dict[str, Any]) -> HomeControlAction:
    return HomeControlAction(
        allowed_user_ids={
            int(value)
            for value in str(config.get("allowed_user_ids", "")).split(",")
            if value.strip()
        },
        allowed_chat_ids={
            int(value)
            for value in str(config.get("allowed_chat_ids", "")).split(",")
            if value.strip()
        },
        gateway_url=str(config["gateway_url"]),
        gateway_token=str(config["gateway_token"]),
        confirmation_db=str(config.get("confirmation_db", "/srv/data/home-control.db")),
        confirmation_ttl=int(config.get("confirmation_ttl", 120)),
        available_scenes=[
            scene.strip()
            for scene in str(config.get("available_scenes", "")).split(",")
            if scene.strip()
        ],
    )


def _configured_action(plugin_config: dict[str, Any]) -> HomeControlAction:
    action = plugin_config.get(_ACTION_INSTANCE_KEY)
    if not isinstance(action, HomeControlAction):
        raise RuntimeError("home-control plugin was not initialized")
    return action


def _reply_markup(reply: dict[str, Any]) -> dict[str, Any] | None:
    keyboard = reply.get("inline_keyboard")
    if not isinstance(keyboard, list):
        return None
    return {"inline_keyboard": keyboard}


@plugin.action(
    "home_control.handle_message",
    description="Process a Telegram message through the home-control allowlist",
    expects={"chat_id": "integer", "text": "string", "from_user_id?": "integer"},
)
def handle_message_action(
    plugin_config: dict[str, Any],
    action: ActionInvocation,
    _runtime: object,
) -> ActionResult:
    act = _configured_action(plugin_config)
    user_id = int(action.args.get("from_user_id", 0))
    chat_id = int(action.args["chat_id"])
    text = str(action.args["text"])
    reply = act.handle_message(user_id=user_id, chat_id=chat_id, text=text)
    outputs: dict[str, Any] = {
        "chat_id": chat_id,
        "text": _truncate_text(str(reply["text"]), _MAX_TELEGRAM_MESSAGE_CHARS),
        "reply_markup": _reply_markup(reply),
    }
    return ActionResult(ok=True, code="home_control.reply", outputs=outputs)


@plugin.action(
    "home_control.handle_callback",
    description="Process a Telegram callback query through the home-control confirmation flow",
    expects={
        "callback_query_id": "string",
        "data": "string",
        "chat_id": "integer",
        "from_user_id?": "integer",
    },
)
def handle_callback_action(
    plugin_config: dict[str, Any],
    action: ActionInvocation,
    _runtime: object,
) -> ActionResult:
    act = _configured_action(plugin_config)
    user_id = int(action.args.get("from_user_id", 0))
    chat_id = int(action.args["chat_id"])
    callback_data = str(action.args["data"])
    reply = act.handle_callback(
        user_id=user_id,
        chat_id=chat_id,
        callback_data=callback_data,
    )
    reply_text = _truncate_text(str(reply["text"]), _MAX_TELEGRAM_MESSAGE_CHARS)
    return ActionResult(
        ok=True,
        code="home_control.callback_reply",
        outputs={
            "chat_id": chat_id,
            "text": reply_text,
            "callback_text": _truncate_text(
                reply_text,
                _MAX_TELEGRAM_CALLBACK_ANSWER_CHARS,
            ),
            "reply_markup": _reply_markup(reply),
        },
    )


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    cfg = dict(config or {})
    missing = [key for key in ("gateway_url", "gateway_token") if not cfg.get(key)]
    if missing:
        raise ValueError(
            "home-control plugin requires configuration fields: " + ", ".join(missing)
        )
    cfg[_ACTION_INSTANCE_KEY] = _build_action(cfg)
    plugin.register_all(registry, cfg)
