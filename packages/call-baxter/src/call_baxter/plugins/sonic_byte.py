from __future__ import annotations

import json
import re
import subprocess
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from threading import Thread
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionExecutionContract, ActionInvocation, ActionResult
from ..registry import Registry

plugin = PluginBuilder("sonic_byte")

_INSPECT_CONTRACT = ActionExecutionContract(
    replay_safety="unknown",
    side_effect_scope="unknown",
    authorization_scope="runtime_local",
    idempotency="unknown",
    retry_safety="unknown",
)
_LOCAL_MUTATION_CONTRACT = ActionExecutionContract(
    replay_safety="non_idempotent",
    side_effect_scope="local",
    authorization_scope="runtime_local",
    idempotency="unsupported",
    retry_safety="unsafe",
)

_NOTE_RE = re.compile(r"^[A-Ga-g][#b]?-?\d+$")
_ALLOWED_WAVEFORMS = frozenset({"sine", "triangle", "saw", "square", "pulse", "fm"})
_ALLOWED_SPACES = frozenset({"dry", "room", "dub"})
_DEFAULT_ALLOWED_PLAYERS = ("pw-play", "paplay", "aplay", "ffplay", "play")

_SOUND_ARGUMENTS: tuple[tuple[str, str, type], ...] = (
    ("root", "--root", str),
    ("a4", "--a4", float),
    ("waveform", "--waveform", str),
    ("space", "--space", str),
    ("sample_rate", "--sample-rate", int),
    ("bars_per_byte", "--bars-per-byte", int),
    ("gain", "--gain", float),
    ("cutoff", "--cutoff", float),
    ("attack_ms", "--attack-ms", float),
    ("decay_ms", "--decay-ms", float),
    ("sustain", "--sustain", float),
    ("release_ms", "--release-ms", float),
    ("tail", "--tail", float),
    ("stereo_width", "--stereo-width", float),
)


class SonicByteConfigError(ValueError):
    """Raised when plugin or action input cannot be represented safely."""


def _string(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SonicByteConfigError(f"{name} must be a non-empty string")
    if "\x00" in value:
        raise SonicByteConfigError(f"{name} cannot contain a NUL byte")
    return value


def _command_prefix(plugin_config: Mapping[str, Any]) -> list[str]:
    configured = plugin_config.get("command", "sonic-byte-codec")
    if isinstance(configured, str):
        return [_string(configured, name="plugin command")]
    if not isinstance(configured, Sequence) or isinstance(configured, (bytes, bytearray)):
        raise SonicByteConfigError("plugin command must be a string or a non-empty string array")
    command = [_string(value, name="plugin command item") for value in configured]
    if not command:
        raise SonicByteConfigError("plugin command cannot be empty")
    return command


def _working_directory(plugin_config: Mapping[str, Any]) -> str | None:
    value = plugin_config.get("cwd")
    if value is None:
        return None
    path = Path(_string(value, name="cwd")).expanduser().resolve()
    if not path.is_dir():
        raise SonicByteConfigError(f"configured cwd is not a directory: {path}")
    return str(path)


def _timeout(plugin_config: Mapping[str, Any], action: ActionInvocation) -> float:
    raw = action.args.get("timeout", plugin_config.get("timeout", 30.0))
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise SonicByteConfigError("timeout must be a number") from exc
    try:
        maximum = float(plugin_config.get("max_timeout", 300.0))
    except (TypeError, ValueError) as exc:
        raise SonicByteConfigError("max_timeout must be a number") from exc
    if maximum < 0.1:
        raise SonicByteConfigError("max_timeout must be at least 0.1 seconds")
    if not 0.1 <= value <= maximum:
        raise SonicByteConfigError(f"timeout must be between 0.1 and {maximum:g} seconds")
    return value


def _encoding(action: ActionInvocation) -> str | None:
    value = action.args.get("encoding")
    if value is None:
        return None
    encoding = _string(value, name="encoding")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", encoding):
        raise SonicByteConfigError("encoding contains unsupported characters")
    return encoding


def _payload(plugin_config: Mapping[str, Any], action: ActionInvocation) -> list[str]:
    raw = action.args.get("payload")
    if not isinstance(raw, list) or not raw:
        raise SonicByteConfigError("payload must be a non-empty array of CLI payload tokens")

    max_tokens = _positive_limit(plugin_config, "max_payload_tokens", 64)
    max_token_bytes = _positive_limit(plugin_config, "max_token_bytes", 16_384)
    max_payload_bytes = _positive_limit(plugin_config, "max_payload_bytes", 65_536)
    if len(raw) > max_tokens:
        raise SonicByteConfigError(f"payload contains {len(raw)} tokens; maximum is {max_tokens}")

    tokens: list[str] = []
    total_bytes = 0
    for index, value in enumerate(raw):
        token = _string(value, name=f"payload[{index}]")
        token_bytes = len(token.encode("utf-8"))
        if token_bytes > max_token_bytes:
            raise SonicByteConfigError(
                f"payload[{index}] is {token_bytes} bytes; maximum is {max_token_bytes}"
            )
        total_bytes += token_bytes
        tokens.append(token)
    if total_bytes > max_payload_bytes:
        raise SonicByteConfigError(
            f"payload is {total_bytes} bytes; maximum is {max_payload_bytes}"
        )
    return tokens


def _positive_limit(plugin_config: Mapping[str, Any], name: str, default: int) -> int:
    raw = plugin_config.get(name, default)
    if isinstance(raw, bool):
        raise SonicByteConfigError(f"{name} must be a positive integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise SonicByteConfigError(f"{name} must be a positive integer") from exc
    if value <= 0:
        raise SonicByteConfigError(f"{name} must be a positive integer")
    return value


def _coerce_number(value: Any, expected: type, *, name: str) -> int | float:
    if isinstance(value, bool):
        raise SonicByteConfigError(f"{name} must be numeric")
    try:
        if expected is int:
            numeric = float(value)
            if not numeric.is_integer():
                raise SonicByteConfigError(f"{name} must be an integer")
            return int(numeric)
        return float(value)
    except (TypeError, ValueError) as exc:
        raise SonicByteConfigError(f"{name} must be numeric") from exc


def _validate_sound_value(name: str, value: Any, expected: type) -> str:
    if expected is str:
        string_value = _string(value, name=name)
        if name == "root" and not _NOTE_RE.fullmatch(string_value):
            raise SonicByteConfigError("root must be a note such as C4, F#3, or Bb2")
        if name == "waveform" and string_value not in _ALLOWED_WAVEFORMS:
            raise SonicByteConfigError(
                f"waveform must be one of: {', '.join(sorted(_ALLOWED_WAVEFORMS))}"
            )
        if name == "space" and string_value not in _ALLOWED_SPACES:
            raise SonicByteConfigError(
                f"space must be one of: {', '.join(sorted(_ALLOWED_SPACES))}"
            )
        return string_value

    number = _coerce_number(value, expected, name=name)
    if name == "a4" and not 20 <= number <= 20_000:
        raise SonicByteConfigError("a4 must be between 20 and 20000 Hz")
    if name == "sample_rate" and not 8_000 <= number <= 192_000:
        raise SonicByteConfigError("sample_rate must be between 8000 and 192000")
    if name == "bars_per_byte" and not 1 <= number <= 64:
        raise SonicByteConfigError("bars_per_byte must be between 1 and 64")
    if name == "gain" and not 0 < number <= 2:
        raise SonicByteConfigError("gain must be greater than 0 and at most 2")
    if name == "cutoff" and not 20 <= number <= 96_000:
        raise SonicByteConfigError("cutoff must be between 20 and 96000 Hz")
    if name in {"attack_ms", "decay_ms", "release_ms"} and not 0 <= number <= 60_000:
        raise SonicByteConfigError(f"{name} must be between 0 and 60000 milliseconds")
    if name == "tail" and not 0 <= number <= 300:
        raise SonicByteConfigError("tail must be between 0 and 300 seconds")
    if name in {"sustain", "stereo_width"} and not 0 <= number <= 1:
        raise SonicByteConfigError(f"{name} must be between 0 and 1")
    return str(number)


def _sound_args(plugin_config: Mapping[str, Any], action: ActionInvocation) -> list[str]:
    defaults = plugin_config.get("sound", {})
    if defaults is None:
        defaults = {}
    if not isinstance(defaults, Mapping):
        raise SonicByteConfigError("plugin sound defaults must be an object")

    result: list[str] = []
    for name, switch, expected in _SOUND_ARGUMENTS:
        if name in action.args:
            raw = action.args[name]
        elif name in defaults:
            raw = defaults[name]
        else:
            continue
        result.extend((switch, _validate_sound_value(name, raw, expected)))
    return result


def _output_directory(plugin_config: Mapping[str, Any]) -> Path:
    default = Path(tempfile.gettempdir()) / "call-baxter" / "sonic-byte"
    configured = plugin_config.get("output_dir", str(default))
    output_dir = Path(_string(configured, name="output_dir")).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


def _output_path(plugin_config: Mapping[str, Any], action: ActionInvocation) -> Path:
    output_dir = _output_directory(plugin_config)
    raw = action.args.get("output")
    if raw is None:
        name = f"sonic-byte-{uuid.uuid4().hex}.wav"
    else:
        name = _string(raw, name="output")
    candidate = Path(name)
    if candidate.is_absolute():
        if not bool(plugin_config.get("allow_absolute_output", False)):
            raise SonicByteConfigError("absolute output paths are disabled")
        resolved = candidate.expanduser().resolve()
    else:
        resolved = (output_dir / candidate).resolve()
        if not resolved.is_relative_to(output_dir):
            raise SonicByteConfigError("output must remain inside the configured output_dir")
    if resolved.suffix.lower() != ".wav":
        raise SonicByteConfigError("output must use the .wav extension")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def _player_args(plugin_config: Mapping[str, Any], action: ActionInvocation) -> list[str]:
    raw = action.args.get("player", plugin_config.get("player"))
    if raw is None:
        return []
    player = _string(raw, name="player")
    allowed_raw = plugin_config.get("allowed_players", _DEFAULT_ALLOWED_PLAYERS)
    if not isinstance(allowed_raw, Sequence) or isinstance(allowed_raw, (str, bytes, bytearray)):
        raise SonicByteConfigError("allowed_players must be an array")
    allowed = {_string(value, name="allowed player") for value in allowed_raw}
    if player not in allowed:
        raise SonicByteConfigError(
            f"player {player!r} is not allowlisted; allowed: {', '.join(sorted(allowed))}"
        )
    return ["--player", player]


def _base_command(
    plugin_config: Mapping[str, Any],
    action: ActionInvocation,
    operation: str,
) -> list[str]:
    command = [*_command_prefix(plugin_config), operation, *_payload(plugin_config, action)]
    encoding = _encoding(action)
    if encoding is not None:
        command.extend(("--encoding", encoding))
    return command


def _json_action_result(
    *,
    code: str,
    command: list[str],
    proc: subprocess.CompletedProcess[str],
) -> ActionResult:
    outputs: dict[str, Any] = {
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "command": command,
    }
    if proc.returncode != 0:
        return ActionResult(
            ok=False,
            code=f"{code}.failed",
            message=proc.stderr.strip() or f"sonic-byte-codec exited with {proc.returncode}",
            outputs=outputs,
        )
    try:
        outputs["result"] = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return ActionResult(
            ok=False,
            code=f"{code}.invalid_json",
            message=f"sonic-byte-codec returned invalid JSON: {exc}",
            outputs=outputs,
        )
    return ActionResult(ok=True, code=code, outputs=outputs)


def _run_json(
    plugin_config: Mapping[str, Any],
    action: ActionInvocation,
    *,
    code: str,
    command: list[str],
) -> ActionResult:
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_timeout(plugin_config, action),
            cwd=_working_directory(plugin_config),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return ActionResult(
            ok=False,
            code=f"{code}.timeout",
            message=f"sonic-byte-codec timed out after {exc.timeout:g} seconds",
            outputs={"command": command, "timeout": exc.timeout},
        )
    except OSError as exc:
        return ActionResult(
            ok=False,
            code=f"{code}.error",
            message=str(exc),
            outputs={"command": command},
        )
    return _json_action_result(code=code, command=command, proc=proc)


def _invalid_result(code: str, exc: SonicByteConfigError) -> ActionResult:
    return ActionResult(ok=False, code=f"{code}.invalid_args", message=str(exc))


def _reap_process(child: subprocess.Popen[bytes]) -> None:
    """Wait for a detached playback child without blocking the rule executor."""
    try:
        child.wait()
    except OSError:
        # The action has already returned and there is no useful recovery path;
        # avoiding a leaked waiter thread is more important than surfacing this.
        return


@plugin.action(
    "sonic_byte.inspect",
    description="Inspect a byte payload using sonic-byte-codec and return its lossless musical mapping",
    expects={"payload": "array", "encoding?": "string", "timeout?": "number"},
    execution_contract=_INSPECT_CONTRACT,
)
def inspect_bytes(
    plugin_config: dict[str, Any], action: ActionInvocation, _runtime: Any
) -> ActionResult:
    code = "sonic_byte.inspect"
    try:
        command = [*_base_command(plugin_config, action, "inspect"), "--json"]
        return _run_json(plugin_config, action, code=code, command=command)
    except SonicByteConfigError as exc:
        return _invalid_result(code, exc)


@plugin.action(
    "sonic_byte.render",
    description="Render a byte payload to a safely constrained stereo WAV file",
    expects={
        "payload": "array",
        "output?": "string",
        "encoding?": "string",
        "root?": "string",
        "a4?": "number",
        "waveform?": "string",
        "space?": "string",
        "sample_rate?": "integer",
        "bars_per_byte?": "integer",
        "gain?": "number",
        "cutoff?": "number",
        "attack_ms?": "number",
        "decay_ms?": "number",
        "sustain?": "number",
        "release_ms?": "number",
        "tail?": "number",
        "stereo_width?": "number",
        "timeout?": "number",
    },
    execution_contract=_LOCAL_MUTATION_CONTRACT,
)
def render_bytes(
    plugin_config: dict[str, Any], action: ActionInvocation, _runtime: Any
) -> ActionResult:
    code = "sonic_byte.render"
    try:
        output = _output_path(plugin_config, action)
        command = [
            *_base_command(plugin_config, action, "render"),
            *_sound_args(plugin_config, action),
            "--output",
            str(output),
            "--json",
        ]
        result = _run_json(plugin_config, action, code=code, command=command)
        if result.ok:
            result.outputs["output_path"] = str(output)
        return result
    except SonicByteConfigError as exc:
        return _invalid_result(code, exc)
    except OSError as exc:
        return ActionResult(ok=False, code=f"{code}.error", message=str(exc))


@plugin.action(
    "sonic_byte.play",
    description="Trigger sonic-byte-codec playback, detached by default for event-driven alerts",
    expects={
        "payload": "array",
        "output?": "string",
        "encoding?": "string",
        "root?": "string",
        "a4?": "number",
        "waveform?": "string",
        "space?": "string",
        "sample_rate?": "integer",
        "bars_per_byte?": "integer",
        "gain?": "number",
        "cutoff?": "number",
        "attack_ms?": "number",
        "decay_ms?": "number",
        "sustain?": "number",
        "release_ms?": "number",
        "tail?": "number",
        "stereo_width?": "number",
        "player?": "string",
        "wait?": "boolean",
        "timeout?": "number",
    },
    execution_contract=_LOCAL_MUTATION_CONTRACT,
)
def play_bytes(
    plugin_config: dict[str, Any], action: ActionInvocation, _runtime: Any
) -> ActionResult:
    code = "sonic_byte.play"
    try:
        if not bool(plugin_config.get("allow_playback", True)):
            raise SonicByteConfigError("playback is disabled by plugin configuration")
        command = [
            *_base_command(plugin_config, action, "play"),
            *_sound_args(plugin_config, action),
            *_player_args(plugin_config, action),
        ]
        output: Path | None = None
        if "output" in action.args:
            output = _output_path(plugin_config, action)
            command.extend(("--output", str(output)))

        wait = bool(action.args.get("wait", not bool(plugin_config.get("detached_playback", True))))
        if wait:
            try:
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=_timeout(plugin_config, action),
                    cwd=_working_directory(plugin_config),
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                return ActionResult(
                    ok=False,
                    code=f"{code}.timeout",
                    message=f"sonic-byte-codec timed out after {exc.timeout:g} seconds",
                    outputs={"command": command, "timeout": exc.timeout},
                )
            except OSError as exc:
                return ActionResult(
                    ok=False,
                    code=f"{code}.error",
                    message=str(exc),
                    outputs={"command": command},
                )
            return ActionResult(
                ok=completed.returncode == 0,
                code=code if completed.returncode == 0 else f"{code}.failed",
                message=(completed.stderr.strip() or None)
                if completed.returncode != 0
                else None,
                outputs={
                    "returncode": completed.returncode,
                    "stdout": completed.stdout,
                    "stderr": completed.stderr,
                    "command": command,
                    "detached": False,
                    "output_path": str(output) if output else None,
                },
            )

        child = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=_working_directory(plugin_config),
            close_fds=True,
            start_new_session=True,
        )
        Thread(
            target=_reap_process,
            args=(child,),
            name=f"sonic-byte-reaper-{child.pid}",
            daemon=True,
        ).start()
        return ActionResult(
            ok=True,
            code=code,
            outputs={
                "pid": child.pid,
                "command": command,
                "detached": True,
                "output_path": str(output) if output else None,
            },
        )
    except SonicByteConfigError as exc:
        return _invalid_result(code, exc)
    except OSError as exc:
        return ActionResult(
            ok=False,
            code=f"{code}.error",
            message=str(exc),
        )


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
