"""TGEX/telegras2 deployment compatibility for Call Baxter.

This module intentionally preserves the old process, environment, webhook, health,
and introspection contracts while executing the replacement Call Baxter runtime.
It does not emulate TGEX's internal plugin/dispatcher Python APIs.
"""

from __future__ import annotations

import argparse
import hmac
import importlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import uvicorn
import yaml
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import RedirectResponse


def _first_env(*names: str, default: str | None = None) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value is not None and value != "":
            return value
    return default


def _env_bool(*names: str, default: bool = False) -> bool:
    value = _first_env(*names)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(*names: str, default: int) -> int:
    value = _first_env(*names)
    return int(value) if value is not None else default


def _env_float(*names: str, default: float) -> float:
    value = _first_env(*names)
    return float(value) if value is not None else default


def _csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _sqlite_path(database_url: str) -> str:
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if database_url.startswith(prefix):
            return database_url[len(prefix) :]
    if "://" in database_url:
        raise ValueError(
            "TGEX compatibility mode currently supports SQLite DATABASE_URL values only"
        )
    return database_url


def _legacy_webhook_path(path_pattern: str, secret: str) -> str:
    path = path_pattern.replace("{secret}", secret).strip()
    return path if path.startswith("/") else f"/{path}"


@dataclass(frozen=True)
class TgexCompatSettings:
    bot_token: str
    mode: str
    webhook_secret: str
    webhook_path: str
    webhook_url: str | None
    webhook_header_secret: str
    persistence_enabled: bool
    projection_database_url: str
    introspection_enabled: bool
    introspection_token: str
    polling_timeout: int
    polling_idle_sleep: float
    polling_error_backoff: float
    host: str
    port: int
    reload: bool
    log_level: str
    state_dir: Path
    api_base: str
    media_storage_mode: str
    media_base_dir: Path
    wordpress_enabled: bool
    wordpress_config: dict[str, Any]
    legacy_plugins: tuple[str, ...]

    @classmethod
    def from_env(cls, *, force_mode: str | None = None) -> "TgexCompatSettings":
        token = _first_env("TELEGRAM_BOT_TOKEN", "BOT_TOKEN", "TGCLI_BOT_TOKEN", default="") or ""
        mode = force_mode or (_first_env("MODE", "BOT_MODE", default="webhook") or "webhook")
        if mode not in {"webhook", "polling"}:
            raise ValueError(f"unsupported TGEX mode: {mode!r}")
        secret = (
            _first_env(
                "WEBHOOK_SECRET",
                "BOT_WEBHOOK_SECRET",
                "TELEGRAM_WEBHOOK_SECRET",
                default="",
            )
            or ""
        )
        explicit_path = _first_env("WEBHOOK_PATH", "BOT_WEBHOOK_PATH")
        prefix = _first_env("WEBHOOK_PREFIX", default="webhook") or "webhook"
        webhook_path = explicit_path or f"{prefix}/{{secret}}"
        database_url = _sqlite_path(
            _first_env(
                "DATABASE_URL",
                "BOT_DATABASE_URL",
                "TGCLI_DATABASE_URL",
                default="./data/telegras2.db",
            )
            or "./data/telegras2.db"
        )
        state_dir = Path(
            _first_env("CALL_BAXTER_TGEX_STATE_DIR", default="./data/call-baxter-tgex")
            or "./data/call-baxter-tgex"
        ).expanduser()

        wp_base_url = _first_env("WP_BASE_URL")
        wp_username = _first_env("WP_USERNAME")
        wp_app_password = _first_env("WP_APP_PASSWORD")
        wp_flag_present = _first_env("WORDPRESS_BRIDGE_ENABLED") is not None
        wordpress_enabled = (
            _env_bool("WORDPRESS_BRIDGE_ENABLED", default=False)
            if wp_flag_present
            else bool(wp_base_url and wp_username and wp_app_password)
        )
        wordpress_config: dict[str, Any] = {
            "base_url": wp_base_url or "",
            "username": wp_username or "",
            "app_password": wp_app_password or "",
            "publish_status": _first_env("WP_POST_STATUS", "WP_PUBLISH_STATUS", default="publish")
            or "publish",
            "post_type": _first_env("WP_POST_TYPE", default="post") or "post",
            "categories": [int(item) for item in _csv(_first_env("WP_CATEGORIES"))],
            "tags": [int(item) for item in _csv(_first_env("WP_TAGS"))],
            "default_author": (
                int(value) if (value := _first_env("WP_DEFAULT_AUTHOR")) is not None else None
            ),
            "dry_run": _env_bool("WP_DRY_RUN", default=False),
            "required_hashtag": _first_env("WP_REQUIRED_HASHTAG", "REQUIRED_HASHTAG"),
            "use_featured_media": _env_bool("WP_USE_FEATURED_MEDIA", default=False),
            "allowed_chat_ids": [
                int(item) for item in _csv(_first_env("TG_ALLOWED_CHAT_IDS", "WP_ALLOWED_CHAT_IDS"))
            ],
            "allowed_channel_usernames": _csv(
                _first_env("TG_ALLOWED_CHANNEL_USERNAMES", "WP_ALLOWED_CHANNELS")
            ),
            "require_channel_post": _env_bool(
                "TG_REQUIRE_CHANNEL_POST", "WP_REQUIRE_CHANNEL_POST", default=False
            ),
            "media_retry_attempts": _env_int("TG_MEDIA_RETRY_ATTEMPTS", default=3),
            "media_retry_backoff_seconds": _env_float(
                "TG_MEDIA_RETRY_BACKOFF_SECONDS", default=1.0
            ),
            "media_group_wait_seconds": _env_float(
                "TG_MEDIA_GROUP_WAIT_TIMEOUT_SECONDS", default=5.0
            ),
        }
        raw_plugins = _first_env("PLUGINS", "BOT_PLUGINS", default="") or ""
        if raw_plugins.strip().startswith("["):
            try:
                parsed_plugins = json.loads(raw_plugins)
                legacy_plugins = tuple(str(item) for item in parsed_plugins)
            except json.JSONDecodeError:
                legacy_plugins = tuple(_csv(raw_plugins))
        else:
            legacy_plugins = tuple(_csv(raw_plugins))

        return cls(
            bot_token=token,
            mode=mode,
            webhook_secret=secret,
            webhook_path=webhook_path,
            webhook_url=_first_env("WEBHOOK_URL", "BOT_WEBHOOK_URL"),
            webhook_header_secret=_first_env(
                "TELEGRAM_WEBHOOK_HEADER_SECRET",
                "WEBHOOK_HEADER_SECRET",
                "BOT_WEBHOOK_HEADER_SECRET",
                default="",
            )
            or "",
            persistence_enabled=_env_bool(
                "PERSISTENCE_ENABLED", "BOT_PERSISTENCE_ENABLED", default=True
            ),
            projection_database_url=database_url,
            introspection_enabled=_env_bool(
                "INTROSPECTION_ENABLED", "BOT_INTROSPECTION_ENABLED", default=True
            ),
            introspection_token=_first_env(
                "INTROSPECTION_TOKEN", "BOT_INTROSPECTION_TOKEN", default=""
            )
            or "",
            polling_timeout=_env_int(
                "POLLING_TIMEOUT", "BOT_POLLING_TIMEOUT", "BOT_POLLING_TIMEOUT_SECONDS", default=30
            ),
            polling_idle_sleep=_env_float(
                "POLLING_IDLE_SLEEP",
                "BOT_POLLING_IDLE_SLEEP",
                "BOT_POLLING_IDLE_SLEEP_SECONDS",
                default=1.0,
            ),
            polling_error_backoff=_env_float(
                "POLLING_ERROR_BACKOFF",
                "BOT_POLLING_ERROR_BACKOFF",
                "BOT_POLLING_ERROR_BACKOFF_SECONDS",
                default=5.0,
            ),
            host=_first_env("HOST", "BOT_HOST", default="0.0.0.0") or "0.0.0.0",
            port=_env_int("PORT", "BOT_PORT", default=8000),
            reload=_env_bool("RELOAD", "BOT_RELOAD", default=False),
            log_level=_first_env("LOG_LEVEL", "BOT_LOG_LEVEL", default="INFO") or "INFO",
            state_dir=state_dir,
            api_base=_first_env("TELEGRAM_API_BASE", default="https://api.telegram.org")
            or "https://api.telegram.org",
            media_storage_mode=_first_env("TG_MEDIA_STORAGE_MODE", default="file") or "file",
            media_base_dir=Path(
                _first_env(
                    "TG_MEDIA_BASE_DIR", "BRIDGE_DOWNLOAD_DIR", default=str(state_dir / "media")
                )
                or str(state_dir / "media")
            ),
            wordpress_enabled=wordpress_enabled,
            wordpress_config=wordpress_config,
            legacy_plugins=legacy_plugins,
        )

    @property
    def runtime_database_url(self) -> str:
        return str(self.state_dir / "call-baxter.db")

    @property
    def config_path(self) -> Path:
        return self.state_dir / "call-baxter-tgex.yml"

    @property
    def rules_dir(self) -> Path:
        return self.state_dir / "rules.d"


def _wordpress_rules() -> dict[str, dict[str, Any]]:
    rules: dict[str, dict[str, Any]] = {}
    for suffix, event_kind in (
        ("message", "telegram.message.*"),
        ("channel-post", "telegram.channel_post.*"),
        ("business-message", "telegram.business_message.*"),
    ):
        rules[f"tgex-wordpress-{suffix}.yml"] = {
            "id": f"tgex-wordpress-{suffix}",
            "enabled": True,
            "match": {"source": "telegram", "kind": event_kind},
            "actions": [
                {
                    "kind": "wordpress.mirror_telegram_message",
                    "args": {"update": "{{ event.attrs.raw_update }}"},
                }
            ],
        }
    rules["tgex-wordpress-flush.yml"] = {
        "id": "tgex-wordpress-flush",
        "enabled": True,
        "match": {"source": "system", "kind": "system.heartbeat"},
        "actions": [{"kind": "wordpress.flush_due_media_groups", "args": {}}],
    }
    return rules


def materialize_compat_config(settings: TgexCompatSettings) -> Path:
    """Write a private generated Call Baxter config and managed compatibility rules."""
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    settings.rules_dir.mkdir(parents=True, exist_ok=True)
    settings.media_base_dir.mkdir(parents=True, exist_ok=True)
    for managed_rule in settings.rules_dir.glob("tgex-wordpress-*.yml"):
        managed_rule.unlink()

    plugins: list[dict[str, Any] | str] = [
        "call_baxter.plugins.system",
        {
            "module": "call_baxter.plugins.telegram",
            "config": {
                "bot_token": settings.bot_token,
                "api_base": settings.api_base,
                "event_source": "telegram",
                "projection_database_url": settings.projection_database_url
                if settings.persistence_enabled
                else None,
                "projection_bot_ref": "bot:main",
                "projection_source": "call-baxter-tgex",
                "projection_media_storage_mode": settings.media_storage_mode,
                "projection_media_base_dir": str(settings.media_base_dir),
            },
        },
    ]
    schedules: list[dict[str, Any]] = []
    if settings.mode == "polling":
        schedules.append(
            {
                "name": "tgex-telegram-poll",
                "poller": "telegram.updates",
                "interval_seconds": max(1, int(settings.polling_idle_sleep)),
                "enabled": True,
                "config": {
                    "timeout": settings.polling_timeout,
                    "limit": 100,
                    "error_backoff_seconds": settings.polling_error_backoff,
                },
            }
        )
    if settings.wordpress_enabled:
        wp_config = {
            **settings.wordpress_config,
            "state_db_path": str(settings.state_dir / "wp-publications.db"),
            "telegram_bot_token": settings.bot_token,
            "telegram_api_base": settings.api_base,
        }
        plugins.append({"module": "cb_wordpress_plugin.plugin", "config": wp_config})
        schedules.append(
            {
                "name": "tgex-wordpress-flush",
                "poller": "system.heartbeat",
                "interval_seconds": max(
                    1, int(float(settings.wordpress_config["media_group_wait_seconds"]))
                ),
                "enabled": True,
                "config": {"message": "tgex-wordpress-flush"},
            }
        )
        for filename, payload in _wordpress_rules().items():
            (settings.rules_dir / filename).write_text(
                yaml.safe_dump(payload, sort_keys=False), encoding="utf-8"
            )

    payload = {
        "plugins": plugins,
        "rules_dir": str(settings.rules_dir.resolve()),
        "schedules": schedules,
    }
    settings.config_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    settings.config_path.chmod(0o600)
    return settings.config_path


def _require_auth(token: str):
    async def dependency(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> None:
        if not token:
            raise HTTPException(status_code=503, detail="Introspection token not configured")
        if not authorization:
            raise HTTPException(status_code=401, detail="Missing bearer token")
        scheme, separator, credentials = authorization.partition(" ")
        if not separator or scheme.casefold() != "bearer":
            raise HTTPException(status_code=401, detail="Missing bearer token")
        provided = credentials.strip()
        if not provided:
            raise HTTPException(status_code=401, detail="Missing bearer token")
        if not hmac.compare_digest(provided, token):
            raise HTTPException(status_code=403, detail="Invalid token")

    return dependency


def _telegram_api(settings: TgexCompatSettings):
    if not settings.bot_token:
        raise HTTPException(status_code=400, detail="Telegram bot token is not configured")
    client_module = importlib.import_module("tg_agent_cli.api.client")
    return client_module.TelegramBotApi(settings.bot_token, settings.api_base)


def _projection_db(settings: TgexCompatSettings, *, init_schema: bool = True):
    store_module = importlib.import_module("tg_agent_cli.store.db")
    db = store_module.Database(settings.projection_database_url)
    if init_schema:
        db.init_schema()
    return db


def _json_field(value: Any, *, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        return json.loads(str(value))
    except json.JSONDecodeError:
        return value


def _projection_route_items(settings: TgexCompatSettings) -> list[dict[str, Any]]:
    db = _projection_db(settings)
    rows = db.query_all(
        """
        SELECT r.id, r.tg_update_row_id, r.subject_ref, r.event_kind,
               r.matched_routes, r.overall_status, r.error, r.received_at,
               r.source, r.raw_update, u.update_id, u.chat_id, c.type AS chat_type
        FROM tg_route_executions r
        LEFT JOIN tg_updates u ON u.id = r.tg_update_row_id
        LEFT JOIN tg_chats c ON c.chat_id = u.chat_id
        ORDER BY r.received_at DESC, r.id DESC
        """
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        handlers = db.query_all(
            """
            SELECT id, route_name, handler_name, ok, result, error,
                   duration_ms, finished_at
            FROM tg_handler_executions
            WHERE route_execution_id = ?
            ORDER BY id ASC
            """,
            (row["id"],),
        )
        items.append(
            {
                "id": int(row["id"]),
                "update_id": row["update_id"],
                "chat_id": row["chat_id"],
                "chat_type": row["chat_type"],
                "raw_update": _json_field(row["raw_update"], default={}),
                "matched_routes": _json_field(row["matched_routes"], default=[]),
                "overall_status": row["overall_status"],
                "error": row["error"],
                "received_at": row["received_at"],
                "source": row["source"],
                "subject_ref": row["subject_ref"],
                "event_kind": row["event_kind"],
                "handler_executions": [
                    {
                        "id": int(handler["id"]),
                        "route_name": handler["route_name"],
                        "handler_name": handler["handler_name"],
                        "ok": bool(handler["ok"]),
                        "result": _json_field(handler["result"], default=None),
                        "error": handler["error"],
                        "duration_ms": handler["duration_ms"],
                        "finished_at": handler["finished_at"],
                    }
                    for handler in handlers
                ],
            }
        )
    return items


def _runtime_route_items(runtime: Any) -> list[dict[str, Any]]:
    rows = runtime.db.query_all(
        "SELECT id, ref, kind, source, subject_ref, occurred_at, received_at "
        "FROM events ORDER BY id DESC"
    )
    return [
        {
            "id": -int(row["id"]),
            "update_id": None,
            "chat_id": None,
            "chat_type": None,
            "raw_update": None,
            "matched_routes": [],
            "overall_status": "processed",
            "error": None,
            "received_at": row["received_at"],
            "source": row["source"],
            "event_ref": row["ref"],
            "event_kind": row["kind"],
            "subject_ref": row["subject_ref"],
            "occurred_at": row["occurred_at"],
            "handler_executions": [],
        }
        for row in rows
    ]


def _combined_route_items(runtime: Any, settings: TgexCompatSettings) -> list[dict[str, Any]]:
    items = [*_projection_route_items(settings), *_runtime_route_items(runtime)]
    return sorted(
        items,
        key=lambda item: (str(item.get("received_at") or ""), int(item["id"])),
        reverse=True,
    )


def register_compat_routes(app: FastAPI, settings: TgexCompatSettings) -> None:
    """Register the externally visible TGEX HTTP contract on a Baxter app."""
    runtime = app.state.runtime
    webhook_path = _legacy_webhook_path(settings.webhook_path, settings.webhook_secret)

    @app.get("/healthz", include_in_schema=False)
    def legacy_health() -> dict[str, str]:
        return {"status": "ok", "service": "telegras2"}

    if settings.mode == "webhook":

        @app.post(webhook_path, include_in_schema=False)
        def legacy_webhook(
            body: dict[str, Any],
            telegram_secret: str | None = Header(
                default=None,
                alias="X-Telegram-Bot-Api-Secret-Token",
            ),
        ) -> dict[str, Any]:
            if settings.webhook_header_secret:
                if telegram_secret is None:
                    raise HTTPException(status_code=401, detail="Missing Telegram webhook secret")
                if not hmac.compare_digest(telegram_secret, settings.webhook_header_secret):
                    raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret")
            return runtime.run_ingress("telegram.update", body).model_dump()

    if not settings.introspection_enabled:
        return

    auth = _require_auth(settings.introspection_token)

    @app.get("/internal/introspection/ui", include_in_schema=False)
    def legacy_ui() -> RedirectResponse:
        return RedirectResponse("/ui")

    @app.get("/internal/introspection/config", include_in_schema=False)
    def legacy_config(_auth: None = Depends(auth)) -> dict[str, Any]:
        bot_api: dict[str, Any]
        try:
            bot_api = _telegram_api(settings).get_webhook_info()
        except Exception as exc:
            bot_api = {"error": str(exc)}
        last = None
        if settings.persistence_enabled:
            row = _projection_db(settings).query_one(
                "SELECT id, update_id, received_at, status, chat_id FROM tg_updates "
                "ORDER BY received_at DESC LIMIT 1"
            )
            if row is not None:
                last = dict(row)
        return {
            "runtime": {
                "service": "telegras2",
                "replacement": "call-baxter",
                "persistence_enabled": settings.persistence_enabled,
                "mode": settings.mode,
            },
            "bot_api": bot_api,
            "last_interaction": last,
        }

    @app.get("/internal/introspection/webhook/status", include_in_schema=False)
    def legacy_webhook_status(_auth: None = Depends(auth)) -> dict[str, Any]:
        return _telegram_api(settings).get_webhook_info()

    @app.delete("/internal/introspection/webhook", include_in_schema=False)
    def legacy_delete_webhook(
        drop_pending_updates: bool = Query(default=False),
        _auth: None = Depends(auth),
    ) -> dict[str, Any]:
        return _telegram_api(settings).delete_webhook(drop_pending_updates=drop_pending_updates)

    @app.get("/internal/introspection/interactions", include_in_schema=False)
    def legacy_interactions(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        _auth: None = Depends(auth),
    ) -> list[dict[str, Any]]:
        rows = _projection_db(settings).query_all(
            """
            SELECT u.id, u.update_id, u.update_type AS kind, u.chat_id,
                   c.type AS chat_type, COALESCE(m.text, m.caption) AS text,
                   u.status, u.error, u.received_at, u.source
            FROM tg_updates u
            LEFT JOIN tg_chats c ON c.chat_id = u.chat_id
            LEFT JOIN tg_messages m ON m.update_row_id = u.id
            ORDER BY u.received_at DESC LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        return [dict(row) for row in rows]

    @app.get("/internal/introspection/interactions/{interaction_id}", include_in_schema=False)
    def legacy_interaction(
        interaction_id: int,
        _auth: None = Depends(auth),
    ) -> dict[str, Any]:
        row = _projection_db(settings).query_one(
            """
            SELECT u.id, u.update_id, u.update_type AS kind, u.chat_id,
                   c.type AS chat_type, COALESCE(m.text, m.caption) AS text,
                   u.status, u.error, u.raw_update, u.received_at,
                   u.processed_at, u.source
            FROM tg_updates u
            LEFT JOIN tg_chats c ON c.chat_id = u.chat_id
            LEFT JOIN tg_messages m ON m.update_row_id = u.id
            WHERE u.id = ?
            """,
            (interaction_id,),
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Interaction not found")
        result = dict(row)
        result["raw_update"] = json.loads(result["raw_update"])
        return result

    @app.get("/internal/introspection/route-executions", include_in_schema=False)
    def legacy_route_executions(
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        _auth: None = Depends(auth),
    ) -> list[dict[str, Any]]:
        return _combined_route_items(runtime, settings)[offset : offset + limit]

    @app.get("/internal/introspection/route-executions/{execution_id}", include_in_schema=False)
    def legacy_route_execution(
        execution_id: int,
        _auth: None = Depends(auth),
    ) -> dict[str, Any]:
        for item in _combined_route_items(runtime, settings):
            if item["id"] == execution_id:
                return item
        raise HTTPException(status_code=404, detail="Execution not found")

    @app.get("/internal/introspection/handlers/stats", include_in_schema=False)
    def legacy_handler_stats(_auth: None = Depends(auth)) -> list[dict[str, Any]]:
        stats: dict[str, dict[str, Any]] = {}
        projection_rows = _projection_db(settings).query_all(
            """
            SELECT handler_name AS handler, COUNT(*) AS runs,
                   SUM(CASE WHEN ok = 1 THEN 1 ELSE 0 END) AS ok_runs,
                   SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS failed_runs,
                   MAX(finished_at) AS last_run_at
            FROM tg_handler_executions
            GROUP BY handler_name
            """
        )
        for row in projection_rows:
            stats[str(row["handler"])] = {
                "handler": row["handler"],
                "runs": int(row["runs"] or 0),
                "ok_runs": int(row["ok_runs"] or 0),
                "failed_runs": int(row["failed_runs"] or 0),
                "last_run_at": row["last_run_at"],
            }
        runtime_rows = runtime.db.query_all(
            """
            SELECT kind AS handler_name, COUNT(*) AS total_count,
                   SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS success_count,
                   SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failure_count,
                   MAX(finished_at) AS last_run_at
            FROM actions GROUP BY kind ORDER BY total_count DESC
            """
        )
        for row in runtime_rows:
            name = str(row["handler_name"])
            current = stats.setdefault(
                name,
                {
                    "handler": name,
                    "runs": 0,
                    "ok_runs": 0,
                    "failed_runs": 0,
                    "last_run_at": None,
                },
            )
            current["runs"] += int(row["total_count"] or 0)
            current["ok_runs"] += int(row["success_count"] or 0)
            current["failed_runs"] += int(row["failure_count"] or 0)
            if str(row["last_run_at"] or "") > str(current["last_run_at"] or ""):
                current["last_run_at"] = row["last_run_at"]
        return [stats[name] for name in sorted(stats)]

    @app.get("/internal/introspection/chats", include_in_schema=False)
    def legacy_chats(
        limit: int = Query(default=200, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
        _auth: None = Depends(auth),
    ) -> dict[str, list[int]]:
        rows = _projection_db(settings).query_all(
            "SELECT chat_id FROM tg_chats ORDER BY last_seen_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return {"chat_ids": [int(row["chat_id"]) for row in rows]}

    @app.get("/internal/introspection/chats/{chat_id}/history", include_in_schema=False)
    def legacy_chat_history(
        chat_id: int,
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
        _auth: None = Depends(auth),
    ) -> dict[str, Any]:
        rows = _projection_db(settings).query_all(
            """
            SELECT u.id AS interaction_id, u.update_id,
                   COALESCE(m.text, m.caption) AS text,
                   u.status, u.received_at
            FROM tg_updates u
            LEFT JOIN tg_messages m ON m.update_row_id = u.id
            WHERE u.chat_id = ?
            ORDER BY u.received_at DESC LIMIT ? OFFSET ?
            """,
            (chat_id, limit, offset),
        )
        return {"chat_id": chat_id, "messages": [dict(row) for row in rows]}


def create_compat_app(settings: TgexCompatSettings | None = None) -> FastAPI:
    settings = settings or TgexCompatSettings.from_env()
    config_path = materialize_compat_config(settings)
    from call_baxter.daemon.app import create_app

    app = create_app(str(config_path), settings.runtime_database_url)
    app.title = "telegras2 (Call Baxter compatibility mode)"
    app.state.tgex_compat_settings = settings
    register_compat_routes(app, settings)
    return app


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, default=str))


def _history_module():
    return importlib.import_module("tg_agent_cli.migrations.tgex")


def _doctor_check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


def run_doctor(settings: TgexCompatSettings, *, online: bool = False) -> dict[str, Any]:
    """Validate a TGEX replacement deployment without exposing credentials."""
    checks: list[dict[str, str]] = []

    if settings.bot_token:
        checks.append(_doctor_check("telegram-token", "pass", "Telegram bot token is configured"))
    else:
        checks.append(_doctor_check("telegram-token", "fail", "Telegram bot token is missing"))

    if settings.mode == "webhook":
        if settings.webhook_secret:
            checks.append(
                _doctor_check("webhook-path-secret", "pass", "Webhook path secret is configured")
            )
        else:
            checks.append(
                _doctor_check(
                    "webhook-path-secret",
                    "warn",
                    "Webhook mode has no path secret; configure WEBHOOK_SECRET or an explicit protected path",
                )
            )
        if settings.webhook_header_secret:
            checks.append(
                _doctor_check(
                    "webhook-header-secret",
                    "pass",
                    "Telegram webhook secret-token header verification is enabled",
                )
            )
        else:
            checks.append(
                _doctor_check(
                    "webhook-header-secret",
                    "warn",
                    "X-Telegram-Bot-Api-Secret-Token verification is not configured",
                )
            )

    if settings.introspection_enabled and not settings.introspection_token:
        checks.append(
            _doctor_check(
                "introspection-token",
                "fail",
                "Introspection is enabled but INTROSPECTION_TOKEN is empty",
            )
        )
    elif settings.introspection_enabled:
        checks.append(
            _doctor_check("introspection-token", "pass", "Introspection bearer token is configured")
        )
    else:
        checks.append(_doctor_check("introspection-token", "pass", "Introspection is disabled"))

    try:
        importlib.import_module("tg_agent_cli")
        checks.append(
            _doctor_check("tg-agent-cli", "pass", "Telegram projection package is installed")
        )
    except Exception as exc:
        checks.append(
            _doctor_check("tg-agent-cli", "fail", f"Telegram projection import failed: {exc}")
        )

    if settings.wordpress_enabled:
        missing = [
            key
            for key in ("base_url", "username", "app_password")
            if not settings.wordpress_config.get(key)
        ]
        if missing:
            checks.append(
                _doctor_check(
                    "wordpress-config",
                    "fail",
                    f"WordPress is enabled but missing: {', '.join(missing)}",
                )
            )
        else:
            try:
                importlib.import_module("cb_wordpress_plugin")
                checks.append(
                    _doctor_check(
                        "wordpress-config",
                        "pass",
                        "WordPress plugin and credentials are configured",
                    )
                )
            except Exception as exc:
                checks.append(
                    _doctor_check(
                        "wordpress-config", "fail", f"WordPress plugin import failed: {exc}"
                    )
                )

    if settings.legacy_plugins:
        checks.append(
            _doctor_check(
                "legacy-plugins",
                "warn",
                f"{len(settings.legacy_plugins)} TGEX Python plugin(s) still require porting",
            )
        )
    else:
        checks.append(
            _doctor_check("legacy-plugins", "pass", "No legacy Python plugins are configured")
        )

    try:
        config_path = materialize_compat_config(settings)
        mode = config_path.stat().st_mode & 0o777
        status = "pass" if mode == 0o600 else "warn"
        checks.append(
            _doctor_check(
                "generated-config",
                status,
                f"Generated compatibility config exists with mode {mode:04o}",
            )
        )
    except Exception as exc:
        checks.append(_doctor_check("generated-config", "fail", f"Config generation failed: {exc}"))

    try:
        db = _projection_db(settings, init_schema=False)
        parent = db.path.parent
        parent.mkdir(parents=True, exist_ok=True)
        writable = os.access(parent, os.W_OK)
        checks.append(
            _doctor_check(
                "projection-database",
                "pass" if writable else "fail",
                f"Projection database path: {db.path}",
            )
        )
        inventory = _history_module().inspect_tgex_history(
            settings.projection_database_url,
            target_db=db,
        )
        if inventory.detected and (
            inventory.pending_interactions or inventory.pending_routes or inventory.pending_handlers
        ):
            checks.append(
                _doctor_check(
                    "legacy-history",
                    "warn",
                    "Legacy TGEX history is pending migration: "
                    f"{inventory.pending_interactions} interactions, "
                    f"{inventory.pending_routes} routes, {inventory.pending_handlers} handlers",
                )
            )
        elif inventory.detected:
            checks.append(
                _doctor_check("legacy-history", "pass", "Legacy TGEX history is migrated")
            )
        else:
            checks.append(
                _doctor_check("legacy-history", "pass", "No legacy TGEX history was detected")
            )
    except Exception as exc:
        checks.append(
            _doctor_check("projection-database", "fail", f"Database inspection failed: {exc}")
        )

    if online and settings.bot_token:
        try:
            api = _telegram_api(settings)
            bot = api.get_me()
            checks.append(
                _doctor_check(
                    "telegram-api",
                    "pass",
                    f"Telegram API reachable as @{bot.get('username') or bot.get('id')}",
                )
            )
            webhook = api.get_webhook_info()
            checks.append(
                _doctor_check(
                    "telegram-webhook",
                    "pass",
                    f"Telegram reports {webhook.get('pending_update_count', 0)} pending update(s)",
                )
            )
        except Exception as exc:
            checks.append(
                _doctor_check("telegram-api", "fail", f"Telegram API check failed: {exc}")
            )

    failures = sum(1 for check in checks if check["status"] == "fail")
    warnings = sum(1 for check in checks if check["status"] == "warn")
    return {
        "ready": failures == 0,
        "mode": settings.mode,
        "failures": failures,
        "warnings": warnings,
        "checks": checks,
    }


def _print_doctor(report: dict[str, Any]) -> None:
    for check in report["checks"]:
        print(f"  [{check['status'].upper():4}] {check['name']}: {check['detail']}")
    print(
        f"Ready: {'yes' if report['ready'] else 'no'} "
        f"({report['failures']} failure(s), {report['warnings']} warning(s))"
    )


def _run_history_migration(
    settings: TgexCompatSettings,
    *,
    source_database: str | None,
    dry_run: bool,
    limit: int | None,
) -> dict[str, Any]:
    target = _projection_db(settings, init_schema=not dry_run)
    report = _history_module().migrate_tgex_history(
        source_database or settings.projection_database_url,
        target,
        bot_ref="bot:main",
        dry_run=dry_run,
        limit=limit,
    )
    return report.to_dict()


def _run_finite_polling(settings: TgexCompatSettings, stop_after_updates: int) -> int:
    """Run polling without the web server until the requested update count is reached."""
    config_path = materialize_compat_config(settings)
    from call_baxter.config import RuntimeFileConfig
    from call_baxter.runtime import build_runtime

    runtime = build_runtime(
        RuntimeFileConfig.load(config_path),
        settings.runtime_database_url,
        mode="local",
    )
    processed = 0
    while processed < stop_after_updates:
        result = runtime.run_poller(
            "telegram.updates",
            {
                "timeout": settings.polling_timeout,
                "limit": min(100, stop_after_updates - processed),
            },
        )
        processed += len(result.emitted_refs)
        if not result.emitted_refs:
            import time

            time.sleep(settings.polling_idle_sleep)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="telegras2",
        description="TGEX-compatible Call Baxter launcher",
    )
    parser.add_argument("--debug", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--plain", action=argparse.BooleanOptionalAction, default=False)
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("--host")
    start.add_argument("--port", type=int)
    start.add_argument("--reload", action=argparse.BooleanOptionalAction, default=None)
    polling = sub.add_parser("polling")
    polling.add_argument("--stop-after-updates", type=int, default=None)
    info = sub.add_parser("webhook-info")
    info.add_argument("--output-format", choices=["json", "table"], default="table")
    set_webhook = sub.add_parser("set-webhook")
    set_webhook.add_argument("--url", required=True)
    set_webhook.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=False)
    delete_webhook = sub.add_parser("delete-webhook")
    delete_webhook.add_argument(
        "--drop-pending", action=argparse.BooleanOptionalAction, default=False
    )
    sub.add_parser("get-me")
    sub.add_parser("db-init")
    sub.add_parser("routes")
    doctor = sub.add_parser("doctor")
    doctor.add_argument("--online", action=argparse.BooleanOptionalAction, default=False)
    doctor.add_argument("--output-format", choices=["json", "table"], default="table")
    migrate = sub.add_parser("migrate-history")
    migrate.add_argument("--source-database")
    migrate.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=False)
    migrate.add_argument("--limit", type=int)
    migrate.add_argument("--output-format", choices=["json", "table"], default="table")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    force_mode = "polling" if args.command == "polling" else None
    settings = TgexCompatSettings.from_env(force_mode=force_mode)
    if settings.legacy_plugins:
        print(
            "warning: TGEX PLUGINS entries use an incompatible Python API and were not loaded; "
            "migrate them to Call Baxter plugins",
            file=sys.stderr,
        )

    if args.command == "doctor":
        report = run_doctor(settings, online=args.online)
        if args.output_format == "json":
            _print_json(report)
        else:
            _print_doctor(report)
        return 0 if report["ready"] else 1

    if args.command == "migrate-history":
        try:
            report = _run_history_migration(
                settings,
                source_database=args.source_database,
                dry_run=args.dry_run,
                limit=args.limit,
            )
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if args.output_format == "json":
            _print_json(report)
        else:
            print(f"  Source detected: {report['detected']}")
            print(
                "  Interactions: "
                f"{report['imported_interactions']} imported, "
                f"{report['linked_existing_interactions']} linked, "
                f"{report['pending_interactions']} pending"
            )
            print(
                f"  Routes: {report['imported_routes']} imported, {report['pending_routes']} pending"
            )
            print(
                f"  Handlers: {report['imported_handlers']} imported, {report['pending_handlers']} pending"
            )
        return 0 if report["detected"] and report["ok"] else 1

    if args.command in {"start", "polling"}:
        if not settings.bot_token:
            print("BOT_TOKEN or TELEGRAM_BOT_TOKEN is required", file=sys.stderr)
            return 2
        if args.command == "polling" and args.stop_after_updates is not None:
            return _run_finite_polling(settings, max(0, args.stop_after_updates))
        app = create_compat_app(settings)
        host = getattr(args, "host", None) or settings.host
        port = getattr(args, "port", None) or settings.port
        reload_enabled = getattr(args, "reload", None)
        if reload_enabled is None:
            reload_enabled = settings.reload
        if reload_enabled:
            uvicorn.run(
                "call_baxter.compat.tgex:create_compat_app",
                factory=True,
                host=host,
                port=port,
                log_level=settings.log_level.lower(),
                reload=True,
            )
        else:
            uvicorn.run(app, host=host, port=port, log_level=settings.log_level.lower())
        return 0

    if args.command == "db-init":
        _projection_db(settings)
        materialize_compat_config(settings)
        print("Database initialized")
        inventory = _history_module().inspect_tgex_history(
            settings.projection_database_url,
            target_db=_projection_db(settings, init_schema=False),
        )
        if inventory.detected and inventory.pending_interactions:
            print(
                f"Legacy TGEX history detected ({inventory.pending_interactions} interaction(s) pending); "
                "run 'telegras2 migrate-history'"
            )
        return 0

    if args.command == "routes":
        app = create_compat_app(settings)
        runtime = app.state.runtime
        for rule in runtime.list_rules():
            print(f"  {rule['id']} (enabled={rule['enabled']}): {rule['match']['kind']}")
        return 0

    try:
        api = _telegram_api(settings)
        if args.command == "webhook-info":
            result = api.get_webhook_info()
            if args.output_format == "json":
                _print_json(result)
            else:
                print(f"  URL: {result.get('url') or 'Not set'}")
                print(f"  Pending updates: {result.get('pending_update_count', 0)}")
                print(f"  Custom certificate: {bool(result.get('has_custom_certificate'))}")
            return 0
        if args.command == "set-webhook":
            if args.dry_run:
                print(f"Would set webhook to: {args.url}")
                return 0
            _print_json(
                api.set_webhook(
                    args.url,
                    secret_token=settings.webhook_header_secret or None,
                )
            )
            return 0
        if args.command == "delete-webhook":
            _print_json(api.delete_webhook(drop_pending_updates=args.drop_pending))
            return 0
        if args.command == "get-me":
            bot = api.get_me()
            print(f"  ID: {bot.get('id', '')}")
            print(f"  Username: @{bot.get('username', '')}")
            print(f"  First name: {bot.get('first_name', '')}")
            if bot.get("last_name"):
                print(f"  Last name: {bot['last_name']}")
            return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
