"""Telegram home-control plugin: strict command allowlist with confirmation gates."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from typing import Any
from urllib.request import Request, urlopen

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult
from ..registry import Registry

plugin = PluginBuilder("home_control")

DESTRUCTIVE_OPS = frozenset({"restart_ha", "reboot_router"})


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
        if scene and all(c.isalnum() or c in "_-" for c in scene):
            return f"scene:{scene}"
    return None


class ConfirmationStore:
    def __init__(self, db_path: str, *, ttl_seconds: int = 120) -> None:
        self._ttl = ttl_seconds
        self._conn = sqlite3.connect(db_path)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS confirmations "
            "(token TEXT PRIMARY KEY, user_id INTEGER, operation TEXT, created_at REAL, consumed INTEGER DEFAULT 0)"
        )
        self._conn.commit()

    def create(self, *, user_id: int, operation: str) -> str:
        token = f"hc:{uuid.uuid4().hex[:16]}"
        self._conn.execute(
            "INSERT INTO confirmations (token, user_id, operation, created_at) VALUES (?, ?, ?, ?)",
            (token, user_id, operation, time.time()),
        )
        self._conn.commit()
        return token

    def consume(self, token: str, *, user_id: int) -> str | None:
        row = self._conn.execute(
            "SELECT operation, user_id, created_at, consumed FROM confirmations WHERE token = ?",
            (token,),
        ).fetchone()
        if row is None:
            return None
        operation, stored_user_id, created_at, consumed = row
        if consumed or stored_user_id != user_id or (time.time() - created_at) > self._ttl:
            return None
        self._conn.execute("UPDATE confirmations SET consumed = 1 WHERE token = ?", (token,))
        self._conn.commit()
        return operation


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
        self.gateway_url = gateway_url.rstrip("/")
        self.gateway_token = gateway_token
        self.confirmations = ConfirmationStore(confirmation_db, ttl_seconds=confirmation_ttl)
        self.available_scenes = available_scenes or []

    def handle_message(self, *, user_id: int, chat_id: int, text: str) -> dict[str, Any]:
        if not self._is_authorized(user_id, chat_id):
            return {"text": "Access denied."}

        operation = parse_command(text)
        if operation is None:
            return {"text": self._help_text()}

        if operation.startswith("scene:"):
            scene_key = operation.removeprefix("scene:")
            if scene_key not in self.available_scenes:
                return {"text": f"Unknown scene. Available: {', '.join(self.available_scenes)}"}

        if operation in DESTRUCTIVE_OPS:
            token = self.confirmations.create(user_id=user_id, operation=operation)
            return {
                "text": f"Confirm {operation.replace('_', ' ')}?",
                "inline_keyboard": [[
                    {"text": "Confirm", "callback_data": token},
                    {"text": "Cancel", "callback_data": f"cancel:{token}"},
                ]],
            }

        return self._execute(operation)

    def handle_callback(self, *, user_id: int, callback_data: str) -> dict[str, Any]:
        if callback_data.startswith("cancel:"):
            return {"text": "Cancelled."}

        operation = self.confirmations.consume(callback_data, user_id=user_id)
        if operation is None:
            return {"text": "Confirmation expired or denied."}

        return self._execute(operation)

    def _execute(self, operation: str) -> dict[str, Any]:
        try:
            result = self._call_gateway(operation)
        except Exception:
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
            return json.load(response)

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


_action_instance: HomeControlAction | None = None


def _get_action(config: dict[str, Any]) -> HomeControlAction:
    global _action_instance
    if _action_instance is None:
        _action_instance = HomeControlAction(
            allowed_user_ids=set(int(x) for x in str(config.get("allowed_user_ids", "")).split(",") if x.strip()),
            allowed_chat_ids=set(int(x) for x in str(config.get("allowed_chat_ids", "")).split(",") if x.strip()),
            gateway_url=str(config["gateway_url"]),
            gateway_token=str(config["gateway_token"]),
            confirmation_db=str(config.get("confirmation_db", "/srv/data/home-control.db")),
            confirmation_ttl=int(config.get("confirmation_ttl", 120)),
            available_scenes=[s.strip() for s in str(config.get("available_scenes", "")).split(",") if s.strip()],
        )
    return _action_instance


@plugin.action(
    "home_control.handle_message",
    description="Process a Telegram message through the home-control allowlist",
    expects={"chat_id": "integer", "text": "string", "from_user_id?": "integer"},
)
def handle_message_action(action: ActionInvocation, _runtime: object) -> ActionResult:
    act = _get_action(action.args.get("_config", {}))
    user_id = int(action.args.get("from_user_id", 0))
    chat_id = int(action.args["chat_id"])
    text = str(action.args["text"])
    reply = act.handle_message(user_id=user_id, chat_id=chat_id, text=text)
    outputs: dict[str, Any] = {"chat_id": chat_id, "text": reply["text"]}
    if "inline_keyboard" in reply:
        outputs["reply_markup"] = json.dumps({"inline_keyboard": reply["inline_keyboard"]})
    return ActionResult(ok=True, code="home_control.reply", outputs=outputs)


@plugin.action(
    "home_control.handle_callback",
    description="Process a Telegram callback query through the home-control confirmation flow",
    expects={"callback_query_id": "string", "data": "string", "from_user_id?": "integer"},
)
def handle_callback_action(action: ActionInvocation, _runtime: object) -> ActionResult:
    act = _get_action(action.args.get("_config", {}))
    user_id = int(action.args.get("from_user_id", 0))
    callback_data = str(action.args["data"])
    reply = act.handle_callback(user_id=user_id, callback_data=callback_data)
    return ActionResult(ok=True, code="home_control.callback_reply", outputs={"text": reply["text"]})


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    cfg = config or {}
    if cfg.get("gateway_url") and cfg.get("gateway_token"):
        _get_action(cfg)
    plugin.register_all(registry, config)
