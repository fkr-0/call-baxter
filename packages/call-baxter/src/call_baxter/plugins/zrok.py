# src/call_baxter/plugins/zrok.py
from __future__ import annotations

import subprocess
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionExecutionContract, ActionInvocation, ActionResult
from ..registry import Registry

plugin = PluginBuilder("zrok")

DEFAULT_ALLOWED_SUBCOMMANDS = frozenset({"share", "status", "version"})

_ZROK_CONTRACT = ActionExecutionContract(
    replay_safety="unknown",
    side_effect_scope="external",
    authorization_scope="runtime_external",
    idempotency="unknown",
    retry_safety="unknown",
)


@plugin.action(
    "zrok.run",
    description="Run an allowlisted zrok CLI subcommand and return stdout/stderr/exit-code",
    expects={"args": "array", "timeout?": "number"},
    execution_contract=_ZROK_CONTRACT,
)
def zrok_run(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    zrok_bin = str(plugin_config.get("zrok_bin", "zrok"))
    sub_args = list(action.args["args"])
    allowed_subcommands = {
        str(value)
        for value in plugin_config.get("allowed_subcommands", DEFAULT_ALLOWED_SUBCOMMANDS)
    }
    if not sub_args:
        return ActionResult(
            ok=False,
            code="zrok.run.invalid_args",
            message="zrok.run requires at least one subcommand argument",
            outputs={"allowed_subcommands": sorted(allowed_subcommands)},
        )
    subcommand = str(sub_args[0])
    if subcommand not in allowed_subcommands:
        return ActionResult(
            ok=False,
            code="zrok.run.disallowed",
            message=f"zrok subcommand {subcommand!r} is not allowlisted",
            outputs={"subcommand": subcommand, "allowed_subcommands": sorted(allowed_subcommands)},
        )
    timeout = float(action.args.get("timeout", plugin_config.get("timeout", 30.0)))
    cmd = [zrok_bin, *sub_args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        return ActionResult(ok=False, code="zrok.run.error", message=str(exc), outputs={"cmd": cmd})
    ok = proc.returncode == 0
    return ActionResult(
        ok=ok,
        code="zrok.run",
        message=proc.stderr.strip() if not ok else None,
        outputs={"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr, "cmd": cmd},
    )


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
