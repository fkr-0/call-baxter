# src/call_baxter/plugins/zrok.py
from __future__ import annotations

import subprocess
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult
from ..registry import Registry

plugin = PluginBuilder("zrok")


@plugin.action(
    "zrok.run",
    description="Run an arbitrary zrok CLI subcommand and return stdout/stderr/exit-code",
    expects={"args": "array", "timeout?": "number"},
)
def zrok_run(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    zrok_bin = str(plugin_config.get("zrok_bin", "zrok"))
    sub_args = list(action.args["args"])
    timeout = float(action.args.get("timeout", plugin_config.get("timeout", 30.0)))
    cmd = [zrok_bin, *sub_args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        return ActionResult(ok=False, code="zrok.run.error", message=str(exc),
                            outputs={"cmd": cmd})
    ok = proc.returncode == 0
    return ActionResult(
        ok=ok,
        code="zrok.run",
        message=proc.stderr.strip() if not ok else None,
        outputs={"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr, "cmd": cmd},
    )


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
