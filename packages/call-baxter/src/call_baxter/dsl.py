# src/call_baxter/dsl.py
from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any, TypeGuard

from .context import ContextFieldSpec, ContextSpec, PrimitiveType
from .models import ActionDefinition, ActionExecutionContract, EventDefinition, IngressDefinition, PollerDefinition
from .registry import Registry

_VALID_TYPES: set[PrimitiveType] = {
    "string",
    "integer",
    "number",
    "boolean",
    "object",
    "json_object",
    "array",
    "datetime",
}


def _is_primitive_type(value: str) -> TypeGuard[PrimitiveType]:
    return value in _VALID_TYPES


def _parse_fields(spec: dict[str, str]) -> ContextSpec:
    """Convert a shorthand dict to ContextSpec.

    Keys ending in '?' are optional; all others are required.
    Values are the PrimitiveType string (e.g. 'string', 'integer').
    """
    required: list[ContextFieldSpec] = []
    optional: list[ContextFieldSpec] = []
    for raw_key, type_str in spec.items():
        is_optional = raw_key.endswith("?")
        name = raw_key.removesuffix("?")
        if not _is_primitive_type(type_str):
            raise ValueError(
                f"field {name!r}: unknown type {type_str!r}. "
                f"Valid types: {', '.join(sorted(_VALID_TYPES))}"
            )
        field = ContextFieldSpec(
            name=name,
            type=type_str,
            description=name.replace("_", " "),
        )
        if is_optional:
            optional.append(field)
        else:
            required.append(field)
    return ContextSpec(required=required, optional=optional)


class PluginBuilder:
    """Collects decorated plugin pieces and wires them into a Registry.

    Usage::

        plugin = PluginBuilder("myplugin")

        @plugin.event("myplugin.thing", description="...", yields={"ref": "string"})
        def _(): pass

        @plugin.action("myplugin.do", description="...", expects={"msg": "string"})
        def do_thing(action, runtime): ...

        def register(registry, config=None):
            plugin.register_all(registry, config)
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._events: list[tuple[EventDefinition, Any]] = []
        self._actions: list[tuple[ActionDefinition, Callable, ActionExecutionContract | None]] = []
        self._pollers: list[tuple[PollerDefinition, Callable]] = []
        self._ingress: list[tuple[IngressDefinition, Callable]] = []

    def event(
        self,
        kind: str,
        *,
        description: str,
        yields: dict[str, str] | None = None,
    ) -> Callable:
        """Declare an event type. The decorated function is a no-op stub."""
        def decorator(fn: Callable) -> Callable:
            defn = EventDefinition(
                kind=kind,
                description=description,
                yields=_parse_fields(yields or {}),
            )
            self._events.append((defn, fn))
            return fn
        return decorator

    def action(
        self,
        kind: str,
        *,
        description: str,
        expects: dict[str, str] | None = None,
        execution_contract: ActionExecutionContract | None = None,
    ) -> Callable:
        """Declare an action type. The decorated function is the executor.

        If the executor's first parameter is named ``plugin_config``, the
        builder will inject the plugin-level config dict at registration time
        via ``functools.partial``.
        """
        def decorator(fn: Callable) -> Callable:
            defn = ActionDefinition(
                kind=kind,
                description=description,
                expects=_parse_fields(expects or {}),
            )
            self._actions.append((defn, fn, execution_contract))
            return fn
        return decorator

    def poller(self, name: str, *, description: str) -> Callable:
        """Declare a poller. The decorated function has signature
        ``(config: dict) -> list[EventEnvelope]``."""
        def decorator(fn: Callable) -> Callable:
            defn = PollerDefinition(name=name, description=description)
            self._pollers.append((defn, fn))
            return fn
        return decorator

    def ingress(self, name: str, *, description: str) -> Callable:
        """Declare an ingress handler. Signature:
        ``(payload: dict) -> list[EventEnvelope]``."""
        def decorator(fn: Callable) -> Callable:
            defn = IngressDefinition(name=name, description=description)
            self._ingress.append((defn, fn))
            return fn
        return decorator

    def register_all(self, registry: Registry, config: dict[str, Any] | None = None) -> None:
        """Wire all collected pieces into *registry* with the given config."""
        cfg = config or {}
        for event_defn, _ in self._events:
            registry.add_event_type(event_defn)
        for action_defn, fn, execution_contract in self._actions:
            executor = _maybe_inject_config(fn, cfg)
            registry.add_action_type(
                action_defn,
                executor=executor,
                execution_contract=execution_contract,
            )
        for poller_defn, fn in self._pollers:
            registry.add_poller(poller_defn, fn)
        for ingress_defn, fn in self._ingress:
            registry.add_ingress(ingress_defn, fn)


def _maybe_inject_config(fn: Callable, config: dict[str, Any]) -> Callable:
    """If fn's first parameter is named 'plugin_config', partial-apply config."""
    params = list(inspect.signature(fn).parameters)
    if params and params[0] == "plugin_config":
        return functools.partial(fn, config)
    return fn
