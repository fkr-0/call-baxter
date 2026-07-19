from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
from threading import Thread
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
import uvicorn

from call_baxter.cli.app import run_cli
from call_baxter.client import HttpRuntimeClient
from call_baxter.daemon.app import _trim_receipts, create_app


def _write_acceptance_runtime(tmp_path: Path) -> tuple[Path, Path]:
    marker_path = tmp_path / "action-complete.txt"
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    (rules_dir / "acceptance.yml").write_text(
        "\n".join(
            [
                "id: operational-todo-acceptance",
                "match:",
                "  source: todo-acceptance",
                "  kind: todo.acceptance.event",
                "actions:",
                "  - kind: todo.acceptance.marker",
                "    args:",
                f"      marker_path: {marker_path}",
                "      delay_seconds: 0.25",
            ]
        ),
        encoding="utf-8",
    )
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        "\n".join(
            [
                "plugins:",
                "  - call_baxter.testing.operational_todo_plugin",
                f"rules_dir: {rules_dir}",
                "schedules: []",
            ]
        ),
        encoding="utf-8",
    )
    return config_path, marker_path


def _wait_for_receipt(client: TestClient, receipt_ref: str) -> dict[str, Any]:
    deadline = time.monotonic() + 3
    receipt: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/v1/ingress/results/{receipt_ref}")
        assert response.status_code == 200
        receipt = response.json()
        if receipt["status"] in {"complete", "failed"}:
            return receipt
        time.sleep(0.01)
    pytest.fail(f"receipt did not finish: {receipt}")


def test_async_ingress_todos_are_end_to_end_and_publish_stays_synchronous(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Regression acceptance for ASYNC-001, ASYNC-002, and ASYNC-003."""
    monkeypatch.setenv("CALL_BAXTER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("CALL_BAXTER_CONFIG_RELOAD_ENABLED", "false")
    monkeypatch.delenv("CALL_BAXTER_API_KEY", raising=False)
    config_path, marker_path = _write_acceptance_runtime(tmp_path)
    app = create_app(str(config_path), str(tmp_path / "state.db"))
    payload = {
        "kind": "todo.acceptance",
        "marker_path": str(marker_path),
        "delay_seconds": 0.25,
    }

    with TestClient(app) as client:
        caplog.set_level(logging.INFO, logger="call_baxter.daemon.app")
        started = time.monotonic()
        response = client.post("/v1/webhooks/todo.acceptance", json=payload)
        elapsed = time.monotonic() - started

        assert response.status_code == 200
        assert elapsed < 0.05
        assert not marker_path.exists()
        receipt = _wait_for_receipt(client, response.json()["ref"])
        assert receipt["status"] == "complete"
        assert marker_path.read_text(encoding="utf-8") == "completed\n"
        assert receipt["result"]["matched_rule_ids"] == ["operational-todo-acceptance"]
        assert receipt["actions"][0]["status"] == "ok"

        marker_path.unlink()
        started = time.monotonic()
        sync_response = client.post("/v1/ingress/todo.acceptance", json=payload)
        sync_elapsed = time.monotonic() - started
        assert sync_response.status_code == 200
        assert sync_elapsed >= 0.20
        assert marker_path.exists()

        marker_path.unlink()
        started = time.monotonic()
        ingress_async_response = client.post(
            "/v1/ingress/todo.acceptance?async=true",
            json=payload,
        )
        ingress_async_elapsed = time.monotonic() - started
        assert ingress_async_response.status_code == 200
        assert ingress_async_elapsed < 0.05
        ingress_async_receipt = _wait_for_receipt(
            client,
            ingress_async_response.json()["ref"],
        )
        assert ingress_async_receipt["status"] == "complete"
        assert marker_path.exists()

        marker_path.unlink()
        started = time.monotonic()
        webhook_sync_response = client.post(
            "/v1/webhooks/todo.acceptance?async=false",
            json=payload,
        )
        webhook_sync_elapsed = time.monotonic() - started
        assert webhook_sync_response.status_code == 200
        assert webhook_sync_elapsed >= 0.20
        assert webhook_sync_response.json()["matched_rule_ids"] == [
            "operational-todo-acceptance"
        ]
        assert marker_path.exists()

        marker_path.unlink()
        started = time.monotonic()
        publish_response = client.post(
            "/v1/events/publish",
            json={
                "source": "todo-acceptance",
                "kind": "todo.acceptance.event",
                "occurred_at": datetime.now(timezone.utc).isoformat(),
                "attrs": payload,
            },
        )
        publish_elapsed = time.monotonic() - started
        assert publish_response.status_code == 200
        assert publish_elapsed >= 0.20
        assert publish_response.json()["action_refs"]
        assert marker_path.exists()

        failed = client.post(
            "/v1/webhooks/todo.acceptance",
            json={"kind": "todo.acceptance", "fail_ingress": True},
        )
        failed_receipt = _wait_for_receipt(client, failed.json()["ref"])
        assert failed_receipt["status"] == "failed"
        assert failed_receipt["error"] == "intentional ingress failure"

    messages = [record.message for record in caplog.records]
    assert any("payload_kind=todo.acceptance" in message for message in messages)
    assert any(
        "source': 'todo-acceptance'" in message
        and "kind': 'todo.acceptance.event'" in message
        and "matched_rule_ids=['operational-todo-acceptance']" in message
        for message in messages
    )
    assert any("Ingress processing failed" in message for message in messages)


def test_receipt_retention_never_evicts_active_ingress() -> None:
    receipts = {
        "ing:active": {"status": "processing"},
        "ing:complete": {"status": "complete"},
    }

    _trim_receipts(receipts, maximum=2)

    assert receipts == {"ing:active": {"status": "processing"}}

    receipts = {
        "ing:accepted": {"status": "accepted"},
        "ing:processing": {"status": "processing"},
    }
    _trim_receipts(receipts, maximum=2)
    assert set(receipts) == {"ing:accepted", "ing:processing"}


def test_config_file_changes_reload_live_and_invalid_config_is_atomic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Regression acceptance for OPS-004."""
    monkeypatch.setenv("CALL_BAXTER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("CALL_BAXTER_CONFIG_RELOAD_ENABLED", "true")
    monkeypatch.setenv("CALL_BAXTER_CONFIG_RELOAD_SECONDS", "0.01")
    rules_a = tmp_path / "rules-a"
    rules_b = tmp_path / "rules-b"
    rules_a.mkdir()
    rules_b.mkdir()
    (rules_b / "reloaded.yml").write_text(
        "id: reloaded-rule\nmatch:\n  kind: system.heartbeat\nactions: []\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        f"plugins:\n  - call_baxter.plugins.system\nrules_dir: {rules_a}\nschedules: []\n",
        encoding="utf-8",
    )
    app = create_app(str(config_path), str(tmp_path / "state.db"))

    with TestClient(app) as client:
        caplog.set_level(logging.INFO, logger="call_baxter.daemon.app")
        assert client.get("/v1/rules").json()["items"] == []

        replacement = tmp_path / "valid-replacement.yml"
        replacement.write_text(
            f"plugins:\n  - call_baxter.plugins.system\nrules_dir: {rules_b}\nschedules: []\n",
            encoding="utf-8",
        )
        replacement.replace(config_path)

        deadline = time.monotonic() + 2
        rules: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            rules = client.get("/v1/rules").json()["items"]
            if [item["id"] for item in rules] == ["reloaded-rule"]:
                break
            time.sleep(0.02)
        assert [item["id"] for item in rules] == ["reloaded-rule"]

        invalid = tmp_path / "invalid-replacement.yml"
        invalid.write_text("plugins: [\n", encoding="utf-8")
        invalid.replace(config_path)
        time.sleep(0.10)
        assert [item["id"] for item in client.get("/v1/rules").json()["items"]] == [
            "reloaded-rule"
        ]

    assert any(
        "Runtime config reloaded automatically" in record.message
        for record in caplog.records
    )
    assert any(
        "Automatic runtime config reload failed" in record.message
        for record in caplog.records
    )


def test_cli_health_reaches_authenticated_daemon_over_real_uds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression acceptance for OPS-005."""
    monkeypatch.setenv("CALL_BAXTER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("CALL_BAXTER_CONFIG_RELOAD_ENABLED", "false")
    monkeypatch.setenv("CALL_BAXTER_API_KEY", "uds-health-token")
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        f"plugins: []\nrules_dir: {rules_dir}\nschedules: []\n",
        encoding="utf-8",
    )
    socket_path = tmp_path / "call-baxter.sock"
    app = create_app(str(config_path), str(tmp_path / "state.db"))
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            uds=str(socket_path),
            log_level="warning",
            access_log=False,
        )
    )
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not socket_path.exists():
        time.sleep(0.01)
    assert socket_path.exists()

    uds_url = f"http+unix://{socket_path}"
    try:
        with HttpRuntimeClient(uds_url) as unauthenticated:
            with pytest.raises(httpx.HTTPStatusError):
                unauthenticated.health()
        output = run_cli(
            [
                "--config-file",
                str(config_path),
                "--daemon-url",
                uds_url,
                "health",
            ]
        )
        assert '"ok": true' in output
        assert '"mode": "daemon"' in output
    finally:
        server.should_exit = True
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_cli_help_documents_environment_expansion() -> None:
    """Regression acceptance for OPS-003."""
    output = run_cli(["--help"])

    assert "${VAR}" in output
    assert "${VAR:-default}" in output
