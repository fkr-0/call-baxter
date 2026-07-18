from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

import call_baxter.compat.tgex as tgex_compat
from call_baxter.compat.tgex import (
    TgexCompatSettings,
    create_compat_app,
    materialize_compat_config,
)
from call_baxter.daemon.app import _run_schedule_loop
from call_baxter.runtime_schedules import ScheduleManager


def _set_minimal_env(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test-token")
    monkeypatch.setenv("MODE", "webhook")
    monkeypatch.setenv("WEBHOOK_SECRET", "legacy-secret")
    monkeypatch.setenv("WEBHOOK_PATH", "webhook/{secret}")
    monkeypatch.setenv("DATABASE_URL", str(tmp_path / "tg.db"))
    monkeypatch.setenv("CALL_BAXTER_TGEX_STATE_DIR", str(tmp_path / "compat"))
    monkeypatch.setenv("INTROSPECTION_ENABLED", "true")
    monkeypatch.setenv("INTROSPECTION_TOKEN", "inspect-me")
    monkeypatch.setenv("WORDPRESS_BRIDGE_ENABLED", "false")


def test_tgex_env_aliases_materialize_polling_and_wordpress(monkeypatch, tmp_path: Path) -> None:
    _set_minimal_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BOT_MODE", "polling")
    monkeypatch.delenv("MODE")
    monkeypatch.setenv("POLLING_TIMEOUT", "17")
    monkeypatch.setenv("POLLING_IDLE_SLEEP", "2")
    monkeypatch.setenv("WORDPRESS_BRIDGE_ENABLED", "true")
    monkeypatch.setenv("WP_BASE_URL", "https://wp.example")
    monkeypatch.setenv("WP_USERNAME", "wp-bot")
    monkeypatch.setenv("WP_APP_PASSWORD", "secret")
    monkeypatch.setenv("WP_POST_TYPE", "page")
    monkeypatch.setenv("WP_CATEGORIES", "4,9")
    monkeypatch.setenv("WP_TAGS", "3,8")
    monkeypatch.setenv("WP_USE_FEATURED_MEDIA", "false")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_HEADER_SECRET", "header-secret")

    settings = TgexCompatSettings.from_env()
    config_path = materialize_compat_config(settings)
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))

    assert settings.mode == "polling"
    assert settings.polling_timeout == 17
    assert settings.wordpress_config["post_type"] == "page"
    assert settings.wordpress_config["categories"] == [4, 9]
    assert settings.wordpress_config["tags"] == [3, 8]
    assert settings.wordpress_config["use_featured_media"] is False
    assert settings.webhook_header_secret == "header-secret"
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    assert any(
        isinstance(item, dict) and item.get("module") == "cb_wordpress_plugin.plugin"
        for item in payload["plugins"]
    )
    assert {item["name"] for item in payload["schedules"]} == {
        "tgex-telegram-poll",
        "tgex-wordpress-flush",
    }
    assert (settings.rules_dir / "tgex-wordpress-channel-post.yml").exists()


def test_tgex_legacy_webhook_health_and_introspection(monkeypatch, tmp_path: Path) -> None:
    _set_minimal_env(monkeypatch, tmp_path)

    class FakeApi:
        def get_webhook_info(self) -> dict[str, object]:
            return {"url": "https://example.test/webhook", "pending_update_count": 2}

        def delete_webhook(self, *, drop_pending_updates: bool) -> dict[str, object]:
            return {"ok": True, "drop_pending_updates": drop_pending_updates}

    monkeypatch.setattr(tgex_compat, "_telegram_api", lambda _settings: FakeApi())
    settings = TgexCompatSettings.from_env()
    app = create_compat_app(settings)

    update = {
        "update_id": 41,
        "message": {
            "message_id": 7,
            "date": 1_720_000_000,
            "text": "hello from the legacy endpoint",
            "chat": {"id": -1001, "type": "channel", "title": "Legacy channel"},
        },
    }
    with TestClient(app) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "service": "telegras2"}

        webhook = client.post("/webhook/legacy-secret", json=update)
        assert webhook.status_code == 200
        assert webhook.json()["ingress_name"] == "telegram.update"
        assert webhook.json()["emitted_refs"]

        assert client.get("/internal/introspection/interactions").status_code == 401
        interactions = client.get(
            "/internal/introspection/interactions",
            headers={"Authorization": "Bearer inspect-me"},
        )
        assert interactions.status_code == 200
        assert interactions.json()[0]["update_id"] == 41
        assert interactions.json()[0]["text"] == "hello from the legacy endpoint"

        headers = {"Authorization": "Bearer inspect-me"}
        assert (
            client.get("/internal/introspection/ui", follow_redirects=False).headers["location"]
            == "/ui"
        )
        assert (
            client.get("/internal/introspection/config", headers=headers).json()[
                "last_interaction"
            ]["update_id"]
            == 41
        )
        assert (
            client.get("/internal/introspection/webhook/status", headers=headers).json()[
                "pending_update_count"
            ]
            == 2
        )
        assert (
            client.delete(
                "/internal/introspection/webhook?drop_pending_updates=true", headers=headers
            ).json()["drop_pending_updates"]
            is True
        )

        interaction_id = interactions.json()[0]["id"]
        interaction = client.get(
            f"/internal/introspection/interactions/{interaction_id}", headers=headers
        )
        assert interaction.status_code == 200
        assert interaction.json()["raw_update"]["update_id"] == 41
        assert (
            client.get("/internal/introspection/interactions/999999", headers=headers).status_code
            == 404
        )

        executions = client.get("/internal/introspection/route-executions", headers=headers).json()
        assert executions
        execution_id = executions[0]["id"]
        assert (
            client.get(
                f"/internal/introspection/route-executions/{execution_id}", headers=headers
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/internal/introspection/route-executions/999999", headers=headers
            ).status_code
            == 404
        )
        assert (
            client.get("/internal/introspection/handlers/stats", headers=headers).status_code == 200
        )

        chats = client.get("/internal/introspection/chats", headers=headers).json()
        assert chats["chat_ids"] == [-1001]
        history = client.get("/internal/introspection/chats/-1001/history", headers=headers).json()
        assert history["messages"][0]["text"] == "hello from the legacy endpoint"
        assert (
            client.get(
                "/internal/introspection/chats", headers={"Authorization": "Bearer wrong"}
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/internal/introspection/chats",
                headers={"Authorization": "bearer inspect-me"},
            ).status_code
            == 200
        )


def test_tgex_webhook_can_require_telegram_secret_header(monkeypatch, tmp_path: Path) -> None:
    _set_minimal_env(monkeypatch, tmp_path)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_HEADER_SECRET", "telegram-secret")
    app = create_compat_app(TgexCompatSettings.from_env())
    update = {
        "update_id": 42,
        "message": {
            "message_id": 8,
            "date": 1_720_000_001,
            "text": "secured",
            "chat": {"id": 1001, "type": "private", "first_name": "User"},
        },
    }

    with TestClient(app) as client:
        assert client.post("/webhook/legacy-secret", json=update).status_code == 401
        assert (
            client.post(
                "/webhook/legacy-secret",
                json=update,
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/webhook/legacy-secret",
                json=update,
                headers={"X-Telegram-Bot-Api-Secret-Token": "telegram-secret"},
            ).status_code
            == 200
        )


def test_tgex_introspection_includes_migrated_route_and_handler_history(
    monkeypatch, tmp_path: Path
) -> None:
    _set_minimal_env(monkeypatch, tmp_path)
    settings = TgexCompatSettings.from_env()
    app = create_compat_app(settings)
    db = tgex_compat._projection_db(settings)
    route_id = db.execute(
        """
        INSERT INTO tg_route_executions
          (tg_update_row_id, subject_ref, event_kind, matched_routes,
           overall_status, error, received_at, source, raw_update)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            None,
            "msg:-1001/7",
            "telegram.channel_post.new",
            '["wordpress"]',
            "processed",
            None,
            "2026-01-02T03:04:05+00:00",
            "webhook",
            '{"update_id":41}',
        ),
    )
    db.execute(
        """
        INSERT INTO tg_handler_executions
          (route_execution_id, route_name, handler_name, ok, result, error,
           started_at, finished_at, duration_ms)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            route_id,
            "wordpress",
            "publish",
            1,
            '{"post_id":99}',
            None,
            "2026-01-02T03:04:05+00:00",
            "2026-01-02T03:04:06+00:00",
            1000,
        ),
    )

    headers = {"Authorization": "Bearer inspect-me"}
    with TestClient(app) as client:
        routes = client.get("/internal/introspection/route-executions", headers=headers).json()
        migrated = next(item for item in routes if item["id"] == route_id)
        assert migrated["matched_routes"] == ["wordpress"]
        assert migrated["handler_executions"][0]["result"]["post_id"] == 99
        detail = client.get(
            f"/internal/introspection/route-executions/{route_id}", headers=headers
        ).json()
        assert detail["event_kind"] == "telegram.channel_post.new"
        stats = client.get("/internal/introspection/handlers/stats", headers=headers).json()
        assert next(item for item in stats if item["handler"] == "publish")["ok_runs"] == 1


def test_tgex_settings_validation_and_legacy_plugin_parsing(monkeypatch, tmp_path: Path) -> None:
    _set_minimal_env(monkeypatch, tmp_path)
    monkeypatch.setenv("PLUGINS", '["one", "two"]')
    assert TgexCompatSettings.from_env().legacy_plugins == ("one", "two")

    monkeypatch.setenv("PLUGINS", "[broken")
    assert TgexCompatSettings.from_env().legacy_plugins == ("[broken",)

    monkeypatch.setenv("MODE", "unsupported")
    with pytest.raises(ValueError, match="unsupported TGEX mode"):
        TgexCompatSettings.from_env()

    monkeypatch.setenv("MODE", "webhook")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example/db")
    with pytest.raises(ValueError, match="supports SQLite"):
        TgexCompatSettings.from_env()


def test_tgex_legacy_cli_contract(monkeypatch, tmp_path: Path, capsys) -> None:
    _set_minimal_env(monkeypatch, tmp_path)

    class FakeApi:
        def get_webhook_info(self) -> dict[str, object]:
            return {
                "url": "https://example.test/webhook",
                "pending_update_count": 3,
                "has_custom_certificate": False,
            }

        def set_webhook(self, url: str, *, secret_token: str | None = None) -> dict[str, object]:
            return {"ok": True, "url": url, "secret_token": secret_token}

        def delete_webhook(self, *, drop_pending_updates: bool) -> dict[str, object]:
            return {"ok": True, "drop_pending_updates": drop_pending_updates}

        def get_me(self) -> dict[str, object]:
            return {
                "id": 1,
                "username": "baxter",
                "first_name": "Call",
                "last_name": "Baxter",
            }

    monkeypatch.setattr(tgex_compat, "_telegram_api", lambda _settings: FakeApi())
    assert tgex_compat.main(["webhook-info"]) == 0
    assert "Pending updates: 3" in capsys.readouterr().out
    assert tgex_compat.main(["webhook-info", "--output-format", "json"]) == 0
    assert '"pending_update_count": 3' in capsys.readouterr().out
    assert tgex_compat.main(["set-webhook", "--url", "https://example.test/new", "--dry-run"]) == 0
    assert "Would set webhook" in capsys.readouterr().out
    assert tgex_compat.main(["set-webhook", "--url", "https://example.test/new"]) == 0
    assert tgex_compat.main(["delete-webhook", "--drop-pending"]) == 0
    assert tgex_compat.main(["get-me"]) == 0
    assert "@baxter" in capsys.readouterr().out

    polling_calls: list[int] = []
    monkeypatch.setattr(
        tgex_compat,
        "_run_finite_polling",
        lambda _settings, count: polling_calls.append(count) or 0,
    )
    assert tgex_compat.main(["polling", "--stop-after-updates", "2"]) == 0
    assert polling_calls == [2]

    uvicorn_calls: list[tuple[object, dict[str, object]]] = []
    monkeypatch.setattr(tgex_compat, "create_compat_app", lambda _settings: object())
    monkeypatch.setattr(
        tgex_compat.uvicorn,
        "run",
        lambda app, **kwargs: uvicorn_calls.append((app, kwargs)),
    )
    assert tgex_compat.main(["start", "--host", "127.0.0.1", "--port", "9001"]) == 0
    assert uvicorn_calls[-1][1]["port"] == 9001
    assert tgex_compat.main(["start", "--reload"]) == 0
    assert uvicorn_calls[-1][1]["factory"] is True

    monkeypatch.setattr(
        tgex_compat,
        "_projection_db",
        lambda _settings, **_kwargs: object(),
    )
    monkeypatch.setattr(
        tgex_compat,
        "_history_module",
        lambda: SimpleNamespace(
            inspect_tgex_history=lambda *_args, **_kwargs: SimpleNamespace(
                detected=False,
                pending_interactions=0,
            )
        ),
    )
    monkeypatch.setattr(
        tgex_compat,
        "materialize_compat_config",
        lambda settings: settings.config_path,
    )
    assert tgex_compat.main(["db-init"]) == 0
    assert "Database initialized" in capsys.readouterr().out

    fake_runtime = SimpleNamespace(
        list_rules=lambda: [{"id": "legacy", "enabled": True, "match": {"kind": "telegram.*"}}]
    )
    fake_app = SimpleNamespace(state=SimpleNamespace(runtime=fake_runtime))
    monkeypatch.setattr(tgex_compat, "create_compat_app", lambda _settings: fake_app)
    assert tgex_compat.main(["routes"]) == 0
    assert "legacy" in capsys.readouterr().out

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.delenv("TGCLI_BOT_TOKEN", raising=False)
    assert tgex_compat.main(["start"]) == 2

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test-token")
    monkeypatch.setattr(
        tgex_compat,
        "_telegram_api",
        lambda _settings: SimpleNamespace(
            get_webhook_info=lambda: (_ for _ in ()).throw(RuntimeError("offline"))
        ),
    )
    assert tgex_compat.main(["webhook-info"]) == 1
    assert "offline" in capsys.readouterr().err


def test_tgex_doctor_and_history_cli(monkeypatch, tmp_path: Path, capsys) -> None:
    _set_minimal_env(monkeypatch, tmp_path)
    report = tgex_compat.run_doctor(TgexCompatSettings.from_env())
    assert report["ready"] is True
    assert any(check["name"] == "projection-database" for check in report["checks"])

    assert tgex_compat.main(["doctor", "--output-format", "json"]) == 0
    assert '"ready": true' in capsys.readouterr().out

    migration_report = {
        "detected": True,
        "ok": True,
        "imported_interactions": 2,
        "linked_existing_interactions": 1,
        "pending_interactions": 0,
        "imported_routes": 3,
        "pending_routes": 0,
        "imported_handlers": 4,
        "pending_handlers": 0,
    }
    monkeypatch.setattr(
        tgex_compat,
        "_run_history_migration",
        lambda *_args, **_kwargs: migration_report,
    )
    assert tgex_compat.main(["migrate-history"]) == 0
    assert "2 imported" in capsys.readouterr().out

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    monkeypatch.setenv("INTROSPECTION_TOKEN", "")
    assert tgex_compat.main(["doctor"]) == 1
    assert "Ready: no" in capsys.readouterr().out


def test_schedule_loop_runs_due_schedules_until_stopped() -> None:
    calls: list[int] = []

    class Runtime:
        def __init__(self, stop_event: asyncio.Event) -> None:
            self.stop_event = stop_event

        def run_due_schedules(self) -> list[dict[str, object]]:
            calls.append(1)
            self.stop_event.set()
            return []

    async def exercise() -> None:
        stop_event = asyncio.Event()
        await _run_schedule_loop(
            Runtime(stop_event),  # type: ignore[arg-type]
            interval_seconds=0.01,
            stop_event=stop_event,
        )

    asyncio.run(exercise())
    assert calls == [1]


def test_schedule_error_backoff_suppresses_immediate_retry() -> None:
    class Database:
        def __init__(self) -> None:
            self.state: dict[tuple[str, str], object] = {}
            self.marked = 0

        def now(self) -> str:
            return datetime.now(timezone.utc).isoformat()

        def due_schedules(self, _now: str) -> list[dict[str, object]]:
            return [
                {
                    "name": "telegram",
                    "poller": "telegram.updates",
                    "interval_seconds": 60,
                    "config": {"error_backoff_seconds": 30},
                }
            ]

        def try_claim_schedule(
            self,
            _name: str,
            *,
            now_iso: str,
            lease_seconds: float,
        ) -> str:
            return 'claim-1'

        def finish_schedule_run(self, _name: str, _token: str) -> bool:
            self.marked += 1
            return True

        def get_plugin_state(self, namespace: str, key: str, default=None):
            return self.state.get((namespace, key), default)

        def set_plugin_state(self, namespace: str, key: str, value: object) -> None:
            self.state[(namespace, key)] = value

    class Events:
        def __init__(self) -> None:
            self.calls = 0

        def run_poller(self, _name: str, _config: dict[str, object]):
            self.calls += 1
            raise RuntimeError("offline")

    database = Database()
    events = Events()
    manager = ScheduleManager(
        SimpleNamespace(retention=SimpleNamespace(enabled=False)),  # type: ignore[arg-type]
        database,  # type: ignore[arg-type]
        events,  # type: ignore[arg-type]
    )

    first = manager.run_due_schedules()
    second = manager.run_due_schedules()

    assert first[0]["error"] == "offline"
    assert second == []
    assert events.calls == 1
    until = database.state[("system.schedule_backoff", "telegram")]
    assert datetime.fromisoformat(str(until)) > datetime.now(timezone.utc) + timedelta(seconds=20)
