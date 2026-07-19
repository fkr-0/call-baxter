from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from call_baxter.config import RuntimeFileConfig
from call_baxter.models import ActionInvocation
from call_baxter.registry import Registry
from call_baxter.runtime import build_runtime


def _load(config: dict | None = None) -> Registry:
    from call_baxter.plugins import sonic_byte

    registry = Registry()
    sonic_byte.register(registry, config or {})
    return registry


def test_actions_registered() -> None:
    registry = _load()
    assert {
        "sonic_byte.inspect",
        "sonic_byte.render",
        "sonic_byte.play",
    }.issubset(registry.action_definitions)


def test_inspect_invokes_structured_command_and_parses_json() -> None:
    registry = _load({"command": ["uv", "run", "--script", "/opt/sonic-byte-codec.py"]})
    completed = MagicMock(
        returncode=0,
        stdout=json.dumps([{"decimal": 171, "hex": "0xAB"}]),
        stderr="",
    )

    with patch("call_baxter.plugins.sonic_byte.subprocess.run", return_value=completed) as run:
        result = registry.action_executors["sonic_byte.inspect"](
            ActionInvocation(kind="sonic_byte.inspect", args={"payload": ["0xAB"]}),
            None,
        )

    assert result.ok
    assert result.outputs["result"][0]["decimal"] == 171
    command = run.call_args.args[0]
    assert command == [
        "uv",
        "run",
        "--script",
        "/opt/sonic-byte-codec.py",
        "inspect",
        "0xAB",
        "--json",
    ]
    assert run.call_args.kwargs["check"] is False


def test_render_constrains_output_and_forwards_sound_options(tmp_path: Path) -> None:
    registry = _load({"output_dir": str(tmp_path), "sound": {"root": "C3", "space": "room"}})
    completed = MagicMock(
        returncode=0,
        stdout=json.dumps({"path": str(tmp_path / "alert.wav"), "byte_count": 1}),
        stderr="",
    )

    with patch("call_baxter.plugins.sonic_byte.subprocess.run", return_value=completed) as run:
        result = registry.action_executors["sonic_byte.render"](
            ActionInvocation(
                kind="sonic_byte.render",
                args={
                    "payload": ["text:done"],
                    "output": "alert.wav",
                    "waveform": "fm",
                    "space": "dub",
                    "gain": 0.8,
                },
            ),
            None,
        )

    assert result.ok
    assert result.outputs["output_path"] == str((tmp_path / "alert.wav").resolve())
    command = run.call_args.args[0]
    assert command[:3] == ["sonic-byte-codec", "render", "text:done"]
    assert command[command.index("--root") + 1] == "C3"
    assert command[command.index("--waveform") + 1] == "fm"
    assert command[command.index("--space") + 1] == "dub"
    assert command[command.index("--gain") + 1] == "0.8"
    assert command[-1] == "--json"


def test_render_rejects_output_path_escape_before_subprocess(tmp_path: Path) -> None:
    registry = _load({"output_dir": str(tmp_path)})
    with patch("call_baxter.plugins.sonic_byte.subprocess.run") as run:
        result = registry.action_executors["sonic_byte.render"](
            ActionInvocation(
                kind="sonic_byte.render",
                args={"payload": ["0xAB"], "output": "../escape.wav"},
            ),
            None,
        )

    assert not result.ok
    assert result.code == "sonic_byte.render.invalid_args"
    run.assert_not_called()


def test_play_is_detached_by_default() -> None:
    registry = _load({"player": "pw-play"})
    process = MagicMock(pid=4242)

    with (
        patch("call_baxter.plugins.sonic_byte.subprocess.Popen", return_value=process) as popen,
        patch("call_baxter.plugins.sonic_byte.Thread") as thread_cls,
    ):
        result = registry.action_executors["sonic_byte.play"](
            ActionInvocation(
                kind="sonic_byte.play",
                args={"payload": ["0xAB"], "waveform": "pulse", "space": "dub"},
            ),
            None,
        )

    assert result.ok
    assert result.outputs["detached"] is True
    assert result.outputs["pid"] == 4242
    command = popen.call_args.args[0]
    assert command[:3] == ["sonic-byte-codec", "play", "0xAB"]
    assert command[command.index("--player") + 1] == "pw-play"
    assert popen.call_args.kwargs["start_new_session"] is True
    assert popen.call_args.kwargs["stdout"] is not None
    thread_cls.return_value.start.assert_called_once_with()


def test_detached_process_reaper_waits() -> None:
    from call_baxter.plugins import sonic_byte

    process = MagicMock()
    sonic_byte._reap_process(process)
    process.wait.assert_called_once_with()


def test_play_wait_reports_command_failure() -> None:
    registry = _load({"detached_playback": False})
    completed = MagicMock(returncode=7, stdout="", stderr="audio device unavailable\n")

    with patch("call_baxter.plugins.sonic_byte.subprocess.run", return_value=completed):
        result = registry.action_executors["sonic_byte.play"](
            ActionInvocation(kind="sonic_byte.play", args={"payload": ["0xAB"]}),
            None,
        )

    assert not result.ok
    assert result.code == "sonic_byte.play.failed"
    assert result.outputs["returncode"] == 7
    assert "audio device" in result.message


def test_rule_trigger_invokes_plugin_action(tmp_path: Path) -> None:
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    (rules_dir / "sonic.yml").write_text(
        "\n".join(
            [
                "id: heartbeat-sonic-byte",
                "enabled: true",
                "match:",
                "  source: system",
                "  kind: system.heartbeat",
                "actions:",
                "  - kind: sonic_byte.play",
                "    args:",
                '      payload: ["0xAB"]',
                "      waveform: fm",
                "      space: room",
            ]
        ),
        encoding="utf-8",
    )
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        "\n".join(
            [
                "plugins:",
                "  - call_baxter.plugins.system",
                "  - module: call_baxter.plugins.sonic_byte",
                "    config:",
                "      command: sonic-byte-codec",
                "      detached_playback: true",
                f"rules_dir: {rules_dir}",
                "schedules:",
                "  - name: heartbeat",
                "    poller: system.heartbeat",
                "    interval_seconds: 1",
                "    enabled: true",
            ]
        ),
        encoding="utf-8",
    )
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path),
        database_url=tmp_path / "state.db",
    )
    process = MagicMock(pid=8128)

    with patch("call_baxter.plugins.sonic_byte.subprocess.Popen", return_value=process) as popen:
        runs = runtime.run_due_schedules()

    assert runs
    popen.assert_called_once()
    command = popen.call_args.args[0]
    assert command[:3] == ["sonic-byte-codec", "play", "0xAB"]
    actions = runtime.list_actions()
    assert actions[0]["kind"] == "sonic_byte.play"
    assert actions[0]["status"] == "ok"
    assert actions[0]["result"]["outputs"]["pid"] == 8128


def test_payload_and_player_are_allowlisted() -> None:
    registry = _load(
        {
            "max_payload_tokens": 1,
            "allowed_players": ["pw-play"],
        }
    )

    with patch("call_baxter.plugins.sonic_byte.subprocess.Popen") as popen:
        too_many = registry.action_executors["sonic_byte.play"](
            ActionInvocation(kind="sonic_byte.play", args={"payload": ["1", "2"]}),
            None,
        )
        bad_player = registry.action_executors["sonic_byte.play"](
            ActionInvocation(
                kind="sonic_byte.play",
                args={"payload": ["1"], "player": "/tmp/fake-player"},
            ),
            None,
        )

    assert too_many.code == "sonic_byte.play.invalid_args"
    assert bad_player.code == "sonic_byte.play.invalid_args"
    popen.assert_not_called()
