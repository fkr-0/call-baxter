# tests/test_dsl.py
from __future__ import annotations
import pytest
from call_baxter.dsl import PluginBuilder
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation, ActionResult, EventEnvelope
from datetime import datetime, timezone


def _make_registry() -> Registry:
    return Registry()


def test_plugin_builder_registers_event():
    plugin = PluginBuilder("test")

    @plugin.event("test.thing", description="A thing happened",
                  yields={"ref": "string", "count?": "integer"})
    def _(): pass

    r = _make_registry()
    plugin.register_all(r, {})

    assert "test.thing" in r.event_definitions
    defn = r.event_definitions["test.thing"]
    assert defn.description == "A thing happened"
    req_names = [f.name for f in defn.yields.required]
    opt_names = [f.name for f in defn.yields.optional]
    assert "ref" in req_names
    assert "count" in opt_names


def test_plugin_builder_registers_action_without_config():
    plugin = PluginBuilder("test")

    @plugin.action("test.do", description="Do something",
                   expects={"message": "string"})
    def do_thing(action: ActionInvocation, _runtime) -> ActionResult:
        return ActionResult(ok=True, code="done", outputs={"echo": action.args["message"]})

    r = _make_registry()
    plugin.register_all(r, {})

    assert "test.do" in r.action_definitions
    assert "test.do" in r.action_executors


def test_plugin_builder_injects_plugin_config_into_action():
    plugin = PluginBuilder("test")

    @plugin.action("test.cfg", description="Needs config",
                   expects={"key": "string"})
    def needs_cfg(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
        return ActionResult(ok=True, code="ok", outputs={"token": plugin_config.get("token")})

    r = _make_registry()
    plugin.register_all(r, {"token": "secret"})

    executor = r.action_executors["test.cfg"]
    inv = ActionInvocation(kind="test.cfg", args={"key": "x"})
    result = executor(inv, None)
    assert result.outputs["token"] == "secret"


def test_plugin_builder_registers_poller():
    plugin = PluginBuilder("test")

    @plugin.poller("test.tick", description="Emit ticks")
    def poll(config: dict) -> list[EventEnvelope]:
        return [EventEnvelope(source="test", kind="test.heartbeat",
                              occurred_at=datetime.now(timezone.utc), attrs={})]

    r = _make_registry()
    plugin.register_all(r, {})

    assert "test.tick" in r.poller_definitions
    assert "test.tick" in r.poller_handlers


def test_plugin_builder_registers_ingress():
    plugin = PluginBuilder("test")

    @plugin.ingress("test.webhook", description="Handle webhook")
    def handle(payload: dict) -> list[EventEnvelope]:
        return []

    r = _make_registry()
    plugin.register_all(r, {})

    assert "test.webhook" in r.ingress_definitions
    assert "test.webhook" in r.ingress_handlers


def test_field_shorthand_types():
    """? suffix on key = optional, no suffix = required."""
    plugin = PluginBuilder("test")

    @plugin.event("test.typed", description="Typed fields",
                  yields={"a": "string", "b?": "integer", "c": "datetime"})
    def _(): pass

    r = _make_registry()
    plugin.register_all(r, {})

    defn = r.event_definitions["test.typed"]
    req = {f.name: f.type for f in defn.yields.required}
    opt = {f.name: f.type for f in defn.yields.optional}
    assert req == {"a": "string", "c": "datetime"}
    assert opt == {"b": "integer"}


def test_action_executor_invocation_without_config():
    """Verify executor can be called and returns correct result."""
    plugin = PluginBuilder("test")

    @plugin.action("test.invoke", description="Invoke me",
                   expects={"message": "string"})
    def do_thing(action: ActionInvocation, _runtime) -> ActionResult:
        return ActionResult(ok=True, code="done", outputs={"echo": action.args["message"]})

    r = _make_registry()
    plugin.register_all(r, None)  # test config=None default

    executor = r.action_executors["test.invoke"]
    inv = ActionInvocation(kind="test.invoke", args={"message": "hello"})
    result = executor(inv, None)
    assert result.ok
    assert result.outputs["echo"] == "hello"


def test_event_with_no_yields():
    """yields=None should produce an empty ContextSpec."""
    plugin = PluginBuilder("test")

    @plugin.event("test.empty", description="No fields")
    def _(): pass

    r = _make_registry()
    plugin.register_all(r, {})

    defn = r.event_definitions["test.empty"]
    assert defn.yields.required == []
    assert defn.yields.optional == []


def test_invalid_type_raises_early():
    plugin = PluginBuilder("test")
    with pytest.raises(ValueError, match="unknown type"):
        @plugin.event("test.bad", description="Bad type",
                      yields={"ref": "str"})  # 'str' is not valid, should be 'string'
        def _(): pass
