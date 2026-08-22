from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .config import RuntimeFileConfig
from .models import (
    ActionInvocation,
    ActionResult,
    EventEnvelope,
    HealthStatus,
    IngressResult,
    PollerRunResult,
    PublishResult,
    RuleSpec,
)
from .plugin_loader import load_plugins
from .registry import Registry
from .rules import load_rules
from .runtime_actions import ActionRunner
from .runtime_events import EventBus
from .runtime_rules import RuleEngine
from .runtime_schedules import ScheduleManager
from .runtime_state import RuntimeState
from .store.db import Database


_log = logging.getLogger(__name__)


def _warn_poller_configuration(config: RuntimeFileConfig) -> None:
    plugin_configs = {
        plugin.module: plugin.config
        for plugin in config.normalized_plugins()
    }
    telegram_config = plugin_configs.get('call_baxter.plugins.telegram', {})
    for schedule in config.schedules:
        if not schedule.enabled or schedule.poller != 'telegram.updates':
            continue
        merged = {**telegram_config, **schedule.config}
        projection_db = (
            merged.get('projection_database_url')
            or merged.get('database_url')
            or merged.get('tg_database_url')
        )
        if merged.get('offset') is None and not projection_db:
            _log.warning(
                "Telegram polling schedule %r has neither an explicit offset nor a projection "
                "database; pending updates will be fetched again on every poll",
                schedule.name,
            )


class RuntimeApp:
    config: RuntimeFileConfig
    db: Database
    state: RuntimeState
    actions: ActionRunner
    rules: RuleEngine
    events: EventBus
    schedules: ScheduleManager
    mode: str

    def __init__(
        self,
        config: RuntimeFileConfig,
        db: Database,
        registry: Registry | None = None,
        rules: RuleEngine | list[RuleSpec] | None = None,
        *,
        state: RuntimeState | None = None,
        actions: ActionRunner | None = None,
        events: EventBus | None = None,
        schedules: ScheduleManager | None = None,
        mode: str = 'local',
    ) -> None:
        self.config = config
        self.db = db
        self.mode = mode

        if state is None:
            initial_registry = registry if registry is not None else Registry()
            initial_rules = rules if isinstance(rules, list) else []
            state = RuntimeState(config=config, registry=initial_registry, rule_specs=initial_rules)
        self.state = state

        self.actions = actions if actions is not None else ActionRunner(db=db, runtime_context=self)
        self.rules = rules if isinstance(rules, RuleEngine) else RuleEngine(db=db, actions=self.actions)
        self.events = events if events is not None else EventBus(state=self.state, rules=self.rules)
        self.schedules = schedules if schedules is not None else ScheduleManager(config=config, db=db, events=self.events)

    def reload(self) -> dict[str, Any]:
        prepared = self.state.prepare_reload()
        self.schedules.sync_config(prepared.config)
        self.state.commit_reload(prepared)
        self.config = prepared.config
        self.schedules.config = prepared.config
        return prepared.result

    def health(self) -> HealthStatus:
        registry, rules = self.state.snapshot()
        return HealthStatus(
            plugin_count=len(registry.loaded_plugins),
            rule_count=len(rules),
            event_count=self.db.table_count('events'),
            action_count=self.db.table_count('actions'),
            schedule_count=self.db.table_count('schedules'),
            mode='daemon' if self.mode == 'daemon' else 'local',
        )

    def publish_event(self, event: EventEnvelope) -> PublishResult:
        return self.events.publish_event(event)

    def execute_action(self, action: ActionInvocation, event: EventEnvelope | None = None) -> tuple[str, ActionResult]:
        registry, _ = self.state.snapshot()
        return self.actions.execute(action, event=event, registry=registry)

    def run_ingress(self, name: str, payload: dict[str, Any]) -> IngressResult:
        return self.events.run_ingress(name, payload)

    def run_poller(self, name: str, config: dict[str, Any] | None = None) -> PollerRunResult:
        return self.events.run_poller(name, config)

    def sync_schedules(self) -> list[dict[str, Any]]:
        return self.schedules.sync_schedules()

    def run_due_schedules(self) -> list[dict[str, Any]]:
        return self.schedules.run_due_schedules()

    def list_events(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self.db.list_events(kind=kind)

    def list_actions(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self.db.list_actions(kind=kind)

    def list_rule_policy_outcomes(
        self,
        event_ref: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.db.list_rule_policy_outcomes(event_ref=event_ref)

    def list_rules(self) -> list[dict[str, Any]]:
        return self.state.list_rules()

    def list_plugins(self) -> list[str]:
        return self.state.list_plugins()

    def list_pollers(self) -> list[dict[str, Any]]:
        return self.state.list_pollers()

    def list_ingress(self) -> list[dict[str, Any]]:
        return self.state.list_ingress()

    def event_context(self, kind: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
        return self.state.event_context(kind)

    def action_context(self, kind: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
        return self.state.action_context(kind)


def build_runtime(config: RuntimeFileConfig, database_url: str | Path, mode: str = 'local') -> RuntimeApp:
    _warn_poller_configuration(config)
    db = Database(database_url)
    db.init_schema()
    registry = Registry()
    load_plugins(
        registry,
        config.normalized_plugins(),
        discover_entry_points=config.discover_entry_points,
        entry_point_groups=config.entry_point_groups,
    )
    rules, _ = load_rules(Path(config.rules_dir), strict=True)
    runtime = RuntimeApp(config=config, db=db, registry=registry, rules=rules, mode=mode)
    runtime.sync_schedules()
    return runtime
