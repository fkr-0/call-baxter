# src/call_baxter/plugins/docker_watch.py
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult, EventEnvelope
from ..registry import Registry

plugin = PluginBuilder("docker")


@plugin.event("docker.container.up",
              description="A Docker container transitioned to running state",
              yields={"name": "string", "container_id": "string", "status": "string"})
def _(): pass


@plugin.event("docker.container.down",
              description="A Docker container transitioned to a non-running state",
              yields={"name": "string", "container_id?": "string",
                      "status?": "string", "reason?": "string"})
def _(): pass  # noqa: F811


@plugin.action("docker.restart",
               description="Restart a Docker container by name or id",
               expects={"name": "string", "timeout?": "integer"})
def docker_restart(action: ActionInvocation, _runtime) -> ActionResult:
    import docker
    client = docker.from_env()
    name = str(action.args["name"])
    timeout = int(action.args.get("timeout", 10))
    container = client.containers.get(name)
    container.restart(timeout=timeout)
    return ActionResult(ok=True, code="docker.restart", outputs={"name": name})


@plugin.poller("docker.containers",
               description="Poll Docker container states and emit up/down events on changes")
def poll_containers(config: dict[str, Any]) -> list[EventEnvelope]:
    import docker
    source = str(config.get("source", "docker"))
    state: dict[str, bool] = config.setdefault("_state", {})
    now = datetime.now(timezone.utc)
    events: list[EventEnvelope] = []

    try:
        client = docker.from_env()
        containers = client.containers.list(all=True)
    except Exception as exc:
        return [EventEnvelope(
            source=source, kind="docker.container.down", occurred_at=now,
            attrs={"name": "docker-daemon", "reason": str(exc)},
        )]

    current: dict[str, tuple[str, bool]] = {}
    for c in containers:
        running = bool(c.attrs.get("State", {}).get("Running", False))
        current[c.name] = (c.id, running)

    for name, (cid, running) in current.items():
        prev = state.get(name)
        if prev is None:
            kind = "docker.container.up" if running else "docker.container.down"
            events.append(EventEnvelope(
                source=source, kind=kind, occurred_at=now,
                attrs={"name": name, "container_id": cid, "status": "running" if running else "stopped"},
            ))
        elif prev != running:
            kind = "docker.container.up" if running else "docker.container.down"
            events.append(EventEnvelope(
                source=source, kind=kind, occurred_at=now,
                attrs={"name": name, "container_id": cid, "status": "running" if running else "stopped"},
            ))
        state[name] = running

    for name in list(state):
        if name not in current:
            del state[name]

    return events


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
