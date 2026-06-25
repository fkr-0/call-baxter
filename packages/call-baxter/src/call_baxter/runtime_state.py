from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any

from .config import RuntimeFileConfig
from .models import RuleSpec
from .plugin_loader import load_plugins
from .registry import Registry
from .rules import load_rules


@dataclass
class RuntimeState:
    config: RuntimeFileConfig
    registry: Registry
    rule_specs: list[RuleSpec]
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def reload(self) -> dict[str, Any]:
        new_registry = Registry()
        load_plugins(
            new_registry,
            self.config.normalized_plugins(),
            discover_entry_points=self.config.discover_entry_points,
            entry_point_groups=self.config.entry_point_groups,
        )
        new_rules, result = load_rules(Path(self.config.rules_dir))
        with self._lock:
            self.registry = new_registry
            self.rule_specs = new_rules
        return {'plugins': new_registry.loaded_plugins, 'rules': result.model_dump()}

    def snapshot(self) -> tuple[Registry, list[RuleSpec]]:
        with self._lock:
            return self.registry, list(self.rule_specs)

    def list_rules(self) -> list[dict[str, Any]]:
        _, rules = self.snapshot()
        return [rule.model_dump() for rule in rules]

    def list_plugins(self) -> list[str]:
        registry, _ = self.snapshot()
        return list(registry.loaded_plugins)

    def list_pollers(self) -> list[dict[str, Any]]:
        registry, _ = self.snapshot()
        return [definition.model_dump() for definition in registry.poller_definitions.values()]

    def list_ingress(self) -> list[dict[str, Any]]:
        registry, _ = self.snapshot()
        return [definition.model_dump() for definition in registry.ingress_definitions.values()]

    def event_context(self, kind: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
        registry, _ = self.snapshot()
        if kind is not None:
            definition = registry.event_definitions.get(kind)
            if definition is None:
                raise KeyError(f'unknown event kind: {kind}')
            return definition.model_dump()
        return [definition.model_dump() for definition in registry.event_definitions.values()]

    def action_context(self, kind: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
        registry, _ = self.snapshot()
        if kind is not None:
            definition = registry.action_definitions.get(kind)
            if definition is None:
                raise KeyError(f'unknown action kind: {kind}')
            return definition.model_dump()
        return [definition.model_dump() for definition in registry.action_definitions.values()]
