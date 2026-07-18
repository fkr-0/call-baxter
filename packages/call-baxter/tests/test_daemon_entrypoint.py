from __future__ import annotations

from typing import Any

from call_baxter.daemon import app as daemon_app


def test_daemon_main_delegates_process_arguments_to_pydantic(monkeypatch) -> None:
    calls: list[tuple[type[Any], list[str] | None]] = []

    def fake_run(settings_type: type[Any], *, cli_args: list[str] | None) -> None:
        calls.append((settings_type, cli_args))

    monkeypatch.setattr(daemon_app.CliApp, "run", fake_run)

    daemon_app.main()
    daemon_app.main(["--config-file", "config.yml"])

    assert calls == [
        (daemon_app.DaemonSettings, None),
        (daemon_app.DaemonSettings, ["--config-file", "config.yml"]),
    ]
