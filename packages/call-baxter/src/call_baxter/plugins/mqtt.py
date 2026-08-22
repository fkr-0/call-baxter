# src/call_baxter/plugins/mqtt.py
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionExecutionContract, ActionInvocation, ActionResult, EventEnvelope
from ..registry import Registry

plugin = PluginBuilder("mqtt")

_PUBLISH_CONTRACT = ActionExecutionContract(
    replay_safety="non_idempotent",
    side_effect_scope="external",
    authorization_scope="runtime_external",
    idempotency="unsupported",
    retry_safety="unsafe",
)


@plugin.event("mqtt.message.received",
              description="A message arrived on a subscribed MQTT topic",
              yields={"topic": "string", "payload": "string", "qos?": "integer"})
def _(): pass


@plugin.poller("mqtt.subscribe",
               description="Subscribe to an MQTT topic and collect messages for one poll window")
def poll_mqtt(config: dict[str, Any]) -> list[EventEnvelope]:
    return asyncio.run(_async_poll(config))


@plugin.action("mqtt.publish",
               description="Publish a message to an MQTT topic",
               expects={"topic": "string", "payload": "string", "qos?": "integer"},
               execution_contract=_PUBLISH_CONTRACT)
def mqtt_publish(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    topic = str(action.args["topic"])
    payload = str(action.args["payload"])
    qos = int(action.args.get("qos", plugin_config.get("qos", 0)))
    asyncio.run(_async_publish(plugin_config, topic, payload, qos))
    return ActionResult(ok=True, code="mqtt.publish",
                        outputs={"topic": topic, "payload": payload})


async def _async_poll(config: dict[str, Any]) -> list[EventEnvelope]:
    import aiomqtt
    host = str(config.get("host", "localhost"))
    port = int(config.get("port", 1883))
    topic = str(config["topic"])
    window = float(config.get("window_seconds", 1.0))
    source = str(config.get("source", "mqtt"))
    events: list[EventEnvelope] = []

    async with aiomqtt.Client(host, port) as client:
        await client.subscribe(topic)
        try:
            async with asyncio.timeout(window):
                async for message in client.messages:
                    events.append(EventEnvelope(
                        source=source,
                        kind="mqtt.message.received",
                        occurred_at=datetime.now(timezone.utc),
                        attrs={
                            "topic": str(message.topic),
                            "payload": message.payload.decode("utf-8", errors="replace"),
                            "qos": message.qos,
                        },
                    ))
        except TimeoutError:
            pass
    return events


async def _async_publish(config: dict[str, Any], topic: str, payload: str, qos: int) -> None:
    import aiomqtt
    host = str(config.get("host", "localhost"))
    port = int(config.get("port", 1883))
    async with aiomqtt.Client(host, port) as client:
        await client.publish(topic, payload.encode(), qos=qos)


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
