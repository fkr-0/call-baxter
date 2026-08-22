# src/call_baxter/plugins/http_poll.py
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from ..dsl import PluginBuilder
from ..models import ActionExecutionContract, ActionInvocation, ActionResult, EventEnvelope
from ..registry import Registry

plugin = PluginBuilder("http")

_REQUEST_CONTRACT = ActionExecutionContract(
    replay_safety="unknown",
    side_effect_scope="external",
    authorization_scope="runtime_external",
    idempotency="unknown",
    retry_safety="unknown",
)


@plugin.event("http.check.ok", description="HTTP health check succeeded",
               yields={"url": "string", "status_code": "integer", "elapsed_ms": "number"})
def _(): pass


@plugin.event("http.check.failed", description="HTTP health check failed",
               yields={"url": "string", "reason": "string", "status_code?": "integer"})
def _(): pass  # noqa: F811


@plugin.action("http.request", description="Send an HTTP request and return the response",
               expects={"method": "string", "url": "string", "body?": "string",
                        "headers?": "object", "timeout?": "number"},
               execution_contract=_REQUEST_CONTRACT)
def http_request(action: ActionInvocation, _runtime) -> ActionResult:
    args = action.args
    resp = httpx.request(
        method=str(args["method"]).upper(),
        url=str(args["url"]),
        content=str(args["body"]).encode() if args.get("body") else None,
        headers=dict(args["headers"]) if args.get("headers") else None,
        timeout=float(args.get("timeout", 10.0)),
    )
    return ActionResult(
        ok=True,
        code="http.request",
        outputs={
            "status_code": resp.status_code,
            "body": resp.text,
            "headers": dict(resp.headers),
        },
    )


@plugin.poller("http.check", description="Poll an HTTP endpoint and emit ok/failed events")
def poll_http(config: dict[str, Any]) -> list[EventEnvelope]:
    url = str(config["url"])
    expect_status = int(config.get("expect_status", 200))
    timeout = float(config.get("timeout", 10.0))
    source = str(config.get("source", "http"))
    now = datetime.now(timezone.utc)

    try:
        resp = httpx.get(url, timeout=timeout)
        elapsed_ms = resp.elapsed.total_seconds() * 1000
        if resp.status_code == expect_status:
            return [EventEnvelope(
                source=source, kind="http.check.ok", occurred_at=now,
                attrs={"url": url, "status_code": resp.status_code, "elapsed_ms": elapsed_ms},
            )]
        return [EventEnvelope(
            source=source, kind="http.check.failed", occurred_at=now,
            attrs={"url": url, "status_code": resp.status_code,
                   "reason": f"unexpected status {resp.status_code}"},
        )]
    except httpx.HTTPError as exc:
        return [EventEnvelope(
            source=source, kind="http.check.failed", occurred_at=now,
            attrs={"url": url, "reason": str(exc)},
        )]


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
