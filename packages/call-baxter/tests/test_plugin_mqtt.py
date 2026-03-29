# tests/test_plugin_mqtt.py
from __future__ import annotations
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation


def _load(config=None):
    from call_baxter.plugins import mqtt
    r = Registry()
    mqtt.register(r, config or {})
    return r


def test_events_and_handlers_registered():
    r = _load()
    assert "mqtt.message.received" in r.event_definitions
    assert "mqtt.subscribe" in r.poller_definitions
    assert "mqtt.publish" in r.action_definitions


def test_poll_receives_messages(monkeypatch):
    """Poller collects messages from aiomqtt and returns events."""
    from call_baxter.plugins import mqtt as mqtt_mod

    async def fake_poll(config):
        from datetime import datetime, timezone
        from call_baxter.models import EventEnvelope
        return [EventEnvelope(
            source="mqtt", kind="mqtt.message.received",
            occurred_at=datetime.now(timezone.utc),
            attrs={"topic": "home/sensor", "payload": "23.5", "qos": 0},
        )]

    monkeypatch.setattr(mqtt_mod, "_async_poll", fake_poll)
    r = _load()
    events = r.poller_handlers["mqtt.subscribe"]({"host": "localhost", "topic": "home/sensor"})
    assert len(events) == 1
    assert events[0].attrs["topic"] == "home/sensor"
    assert events[0].attrs["payload"] == "23.5"


def test_publish_action(monkeypatch):
    from call_baxter.plugins import mqtt as mqtt_mod

    published = {}

    async def fake_publish(config, topic, payload, qos):
        published["topic"] = topic
        published["payload"] = payload

    monkeypatch.setattr(mqtt_mod, "_async_publish", fake_publish)
    r = _load()
    inv = ActionInvocation(kind="mqtt.publish",
                           args={"topic": "home/lamp", "payload": "on"})
    result = r.action_executors["mqtt.publish"](inv, None)
    assert result.ok
    assert published["topic"] == "home/lamp"
    assert published["payload"] == "on"


def test_publish_uses_plugin_config_host(monkeypatch):
    from call_baxter.plugins import mqtt as mqtt_mod

    captured = {}

    async def fake_publish(config, topic, payload, qos):
        captured["host"] = config.get("host")

    monkeypatch.setattr(mqtt_mod, "_async_publish", fake_publish)

    from call_baxter.plugins import mqtt as mqtt_mod2
    r = Registry()
    mqtt_mod2.register(r, {"host": "mqtt.home", "port": 1883})

    inv = ActionInvocation(kind="mqtt.publish", args={"topic": "t", "payload": "v"})
    r.action_executors["mqtt.publish"](inv, None)
    assert captured["host"] == "mqtt.home"
