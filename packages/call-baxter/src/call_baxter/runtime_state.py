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


@dataclass(frozen=True)
class PreparedRuntimeState:
    config: RuntimeFileConfig
    registry: Registry
    rule_specs: list[RuleSpec]
    result: dict[str, Any]


@dataclass
class RuntimeState:
    config: RuntimeFileConfig
    registry: Registry
    rule_specs: list[RuleSpec]
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)
    _revision: int = field(default=0, init=False, repr=False)

    def prepare_reload(self) -> PreparedRuntimeState:
        """Load and validate replacement runtime state without publishing it."""
        new_config = (
            RuntimeFileConfig.load(self.config.config_path)
            if self.config.config_path is not None
            else self.config
        )
        new_registry = Registry()
        load_plugins(
            new_registry,
            new_config.normalized_plugins(),
            discover_entry_points=new_config.discover_entry_points,
            entry_point_groups=new_config.entry_point_groups,
        )
        new_rules, result = load_rules(Path(new_config.rules_dir), strict=True)
        return PreparedRuntimeState(
            config=new_config,
            registry=new_registry,
            rule_specs=new_rules,
            result={
                'config_path': new_config.config_path,
                'plugins': new_registry.loaded_plugins,
                'rules': result.model_dump(),
            },
        )

    def commit_reload(self, prepared: PreparedRuntimeState) -> None:
        """Atomically publish a fully prepared runtime state."""
        with self._lock:
            self.config = prepared.config
            self.registry = prepared.registry
            self.rule_specs = prepared.rule_specs
            self._revision += 1

    def reload(self) -> dict[str, Any]:
        prepared = self.prepare_reload()
        self.commit_reload(prepared)
        return prepared.result

    def snapshot(self) -> tuple[Registry, list[RuleSpec]]:
        registry, rules, _ = self.snapshot_with_revision()
        return registry, rules

    def snapshot_with_revision(self) -> tuple[Registry, list[RuleSpec], int]:
        """Return one atomic runtime snapshot plus its process-local reload revision.

        The revision advances for every committed reload, including semantically
        equivalent replacements. It is intentionally process-local: it detects
        reloads during one analysis but is not durable evidence across restarts.
        """
        with self._lock:
            return self.registry, list(self.rule_specs), self._revision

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
