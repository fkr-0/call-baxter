from __future__ import annotations

from types import ModuleType
import sys

import pytest

from call_baxter.config import PluginSpec
from call_baxter.context import ContextSpec
from call_baxter.models import (
    ActionDefinition,
    EventDefinition,
    IngressDefinition,
    PollerDefinition,
)
from call_baxter.plugin_loader import load_plugins
from call_baxter.registry import Registry


def test_registry_rejects_duplicate_contract_names() -> None:
    registry = Registry()
    event = EventDefinition(kind='test.event', description='event', yields=ContextSpec())
    action = ActionDefinition(kind='test.action', description='action', expects=ContextSpec())
    ingress = IngressDefinition(name='test.ingress', description='ingress')
    poller = PollerDefinition(name='test.poller', description='poller')

    registry.add_event_type(event)
    registry.add_action_type(action)
    registry.add_ingress(ingress, lambda payload: [])
    registry.add_poller(poller, lambda config: [])

    with pytest.raises(ValueError, match='duplicate event kind'):
        registry.add_event_type(event)
    with pytest.raises(ValueError, match='duplicate action kind'):
        registry.add_action_type(action)
    with pytest.raises(ValueError, match='duplicate ingress name'):
        registry.add_ingress(ingress, lambda payload: [])
    with pytest.raises(ValueError, match='duplicate poller name'):
        registry.add_poller(poller, lambda config: [])


def test_configured_plugin_without_register_is_rejected() -> None:
    module = ModuleType('tests.plugin_without_register')
    sys.modules[module.__name__] = module

    with pytest.raises(ValueError, match='has no callable register'):
        load_plugins(Registry(), [PluginSpec(module=module.__name__)])


def test_plugin_contract_collision_fails_instead_of_overwriting() -> None:
    first = ModuleType('tests.plugin_collision_first')
    second = ModuleType('tests.plugin_collision_second')

    def register_first(registry: Registry) -> None:
        registry.add_event_type(
            EventDefinition(kind='shared.event', description='first', yields=ContextSpec())
        )

    def register_second(registry: Registry) -> None:
        registry.add_event_type(
            EventDefinition(kind='shared.event', description='second', yields=ContextSpec())
        )

    first.register = register_first  # type: ignore[attr-defined]
    second.register = register_second  # type: ignore[attr-defined]
    sys.modules[first.__name__] = first
    sys.modules[second.__name__] = second

    with pytest.raises(ValueError, match='duplicate event kind registered: shared.event'):
        load_plugins(
            Registry(),
            [PluginSpec(module=first.__name__), PluginSpec(module=second.__name__)],
        )
