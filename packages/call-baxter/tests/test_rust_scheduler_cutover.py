from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from call_baxter.config import RuntimeFileConfig
from call_baxter.daemon.app import create_app
from call_baxter.runtime import build_runtime
from call_baxter.runtime_schedules import (
    RUST_SCHEDULER_CUTOVER_ACK,
    RUST_SCHEDULER_CUTOVER_ACK_ENV,
    SchedulerWriterConflict,
    SchedulerWriterDelegated,
    exclusive_scheduler_writer_lock,
)


def _config(tmp_path: Path) -> Path:
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        "\n".join(
            [
                "plugins:",
                "  - call_baxter.plugins.system",
                f"rules_dir: {rules_dir}",
                "schedules:",
                "  - name: heartbeat",
                "    poller: system.heartbeat",
                "    interval_seconds: 5",
                "    enabled: true",
                "    config:",
                "      message: delegated",
                "retention:",
                "  enabled: true",
                "  events_days: 7",
                "  actions_days: 14",
                "  cleanup_interval_seconds: 3600",
            ]
        ),
        encoding="utf-8",
    )
    return config_path


def test_rust_writer_mode_keeps_python_scheduler_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CALL_BAXTER_SCHEDULER_WRITER", "rust")
    monkeypatch.setenv(RUST_SCHEDULER_CUTOVER_ACK_ENV, RUST_SCHEDULER_CUTOVER_ACK)
    config_path = _config(tmp_path)
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path), database_url=tmp_path / "state.db"
    )

    assert runtime.db.list_schedules() == []
    with pytest.raises(SchedulerWriterDelegated, match="delegated to 'rust'"):
        runtime.run_due_schedules()


def test_python_writer_lock_rejects_a_second_scheduler_owner(tmp_path: Path) -> None:
    lock_path = tmp_path / "state.db.scheduler-writer.lock"
    with exclusive_scheduler_writer_lock(lock_path):
        with pytest.raises(SchedulerWriterConflict, match="already held"):
            with exclusive_scheduler_writer_lock(lock_path):
                pass

    with exclusive_scheduler_writer_lock(lock_path):
        pass


def test_daemon_exposes_rust_projection_and_blocks_manual_python_scheduler_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CALL_BAXTER_SCHEDULER_WRITER", "rust")
    monkeypatch.setenv(RUST_SCHEDULER_CUTOVER_ACK_ENV, RUST_SCHEDULER_CUTOVER_ACK)
    monkeypatch.setenv("CALL_BAXTER_SCHEDULER_ENABLED", "true")
    monkeypatch.setenv("CALL_BAXTER_CONFIG_RELOAD_ENABLED", "false")
    config_path = _config(tmp_path)
    app = create_app(str(config_path), str(tmp_path / "state.db"))

    with TestClient(app) as client:
        projection = client.get("/v1/runtime/scheduler-config")
        assert projection.status_code == 200
        payload = projection.json()
        assert payload["schema"] == "call-baxter-scheduler-projection/1"
        assert payload["scheduler_writer"] == "rust"
        assert payload["cutover_ack"] == RUST_SCHEDULER_CUTOVER_ACK
        assert payload["schedules"] == [
            {
                "name": "heartbeat",
                "poller": "system.heartbeat",
                "interval_seconds": 5,
                "enabled": True,
                "config": {"message": "delegated"},
            }
        ]
        assert payload["retention"] == {
            "enabled": True,
            "events_days": 7,
            "actions_days": 14,
            "cleanup_interval_seconds": 3600,
        }

        assert client.post("/v1/schedules/sync").status_code == 409
        assert client.post("/v1/schedules/run-due").status_code == 409

    assert app.state.runtime.db.list_schedules() == []


def test_rust_writer_mode_requires_explicit_versioned_cutover_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CALL_BAXTER_SCHEDULER_WRITER", "rust")
    monkeypatch.delenv(RUST_SCHEDULER_CUTOVER_ACK_ENV, raising=False)
    config_path = _config(tmp_path)

    with pytest.raises(ValueError, match=RUST_SCHEDULER_CUTOVER_ACK_ENV):
        build_runtime(
            RuntimeFileConfig.load(config_path), database_url=tmp_path / "state.db"
        )
