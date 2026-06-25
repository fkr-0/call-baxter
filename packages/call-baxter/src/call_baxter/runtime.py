from __future__ import annotations

from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from fnmatch import fnmatch
from threading import RLock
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
from .store.db import Database
from .template import render_payload


@dataclass
class RuntimeApp:
    config: RuntimeFileConfig
    db: Database
    registry: Registry
    rules: list[RuleSpec]
    mode: str = 'local'
    _state_lock: RLock = field(default_factory=RLock, init=False, repr=False)
    _executor: ThreadPoolExecutor | None = field(default=None, init=False, repr=False)

    def reload(self) -> dict[str, Any]:
        new_registry = Registry()
        load_plugins(
            new_registry,
            self.config.normalized_plugins(),
            discover_entry_points=self.config.discover_entry_points,
            entry_point_groups=self.config.entry_point_groups,
        )
        new_rules, result = load_rules(Path(self.config.rules_dir))
        with self._state_lock:
            self.registry = new_registry
            self.rules = new_rules
        self.sync_schedules()
        return {'plugins': new_registry.loaded_plugins, 'rules': result.model_dump()}

    def _snapshot(self) -> tuple[Registry, list[RuleSpec]]:
        with self._state_lock:
            return self.registry, list(self.rules)

    def _parallel_executor(self) -> ThreadPoolExecutor:
        with self._state_lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor()
            return self._executor

    def health(self) -> HealthStatus:
        registry, rules = self._snapshot()
        return HealthStatus(
            plugin_count=len(registry.loaded_plugins),
            rule_count=len(rules),
            event_count=self.db.table_count('events'),
            action_count=self.db.table_count('actions'),
            schedule_count=self.db.table_count('schedules'),
            mode='daemon' if self.mode == 'daemon' else 'local',
        )

    def publish_event(self, event: EventEnvelope) -> PublishResult:
        registry, rules = self._snapshot()
        definition = registry.event_definitions.get(event.kind)
        if definition is None:
            raise KeyError(f'unknown event kind: {event.kind}')
        errors = _validate_payload(definition.yields, event.attrs)
        if errors:
            raise ValueError('; '.join(errors))
        event_ref = self.db.record_event(
            source=event.source,
            kind=event.kind,
            subject_ref=event.subject_ref,
            occurred_at=event.occurred_at.isoformat(),
            attrs=event.attrs,
            raw_ref=event.raw_ref,
            trace_id=event.trace_id,
            cancel_propagation=event.cancel_propagation,
        )
        matched_rule_ids: list[str] = []
        action_refs: list[str] = []
        for rule in rules:
            if not _matches(rule, event):
                continue
            matched_rule_ids.append(rule.id)
            if rule.execution_mode == 'parallel' and len(rule.actions) > 1:
                pool = self._parallel_executor()
                futures = [pool.submit(self._run_action_chain, action, event, registry) for action in rule.actions]
                for fut in futures:
                    try:
                        refs, ok = fut.result()
                    except Exception:
                        refs, ok = [], False
                    action_refs.extend(refs)
                    if not ok and rule.stop_on_error:
                        break
            else:
                for action in rule.actions:
                    refs, ok = self._run_action_chain(action, event, registry)
                    action_refs.extend(refs)
                    if not ok and rule.stop_on_error:
                        break
            if event.cancel_propagation:
                break
        return PublishResult(event_ref=event_ref, matched_rule_ids=matched_rule_ids, action_refs=action_refs)

    def _run_action_chain(self, action: ActionInvocation, event: EventEnvelope, registry: Registry) -> tuple[list[str], bool]:
        refs: list[str] = []
        rendered = action.model_copy(update={'args': render_payload(action.args, event)})
        action_ref, result = self._execute_action(rendered, event=event, registry=registry)
        refs.append(action_ref)
        for follow_up in (rendered.on_success if result.ok else rendered.on_error):
            follow_rendered = follow_up.model_copy(update={'args': render_payload(follow_up.args, event, result)})
            follow_ref, _ = self._execute_action(follow_rendered, event=event, registry=registry)
            refs.append(follow_ref)
        return refs, result.ok

    def execute_action(self, action: ActionInvocation, event: EventEnvelope | None = None) -> tuple[str, ActionResult]:
        registry, _ = self._snapshot()
        return self._execute_action(action, event=event, registry=registry)

    def _execute_action(self, action: ActionInvocation, event: EventEnvelope | None, registry: Registry) -> tuple[str, ActionResult]:
        definition = registry.action_definitions.get(action.kind)
        if definition is None:
            raise KeyError(f'unknown action kind: {action.kind}')
        errors = _validate_payload(definition.expects, action.args)
        if errors:
            raise ValueError('; '.join(errors))
        action_ref = self.db.record_action(action.kind, action.subject_ref or (event.subject_ref if event else None), action.args)
        executor = registry.action_executors.get(action.kind)
        if executor is None:
            result = ActionResult(ok=True, code='dry-run', message='no executor registered', outputs={'action_ref': action_ref})
        else:
            result = executor(action, self)
        self.db.finish_action(action_ref, 'ok' if result.ok else 'error', result.model_dump(), None if result.ok else result.message)
        return action_ref, result

    def run_ingress(self, name: str, payload: dict[str, Any]) -> IngressResult:
        registry, _ = self._snapshot()
        handler = registry.ingress_handlers.get(name)
        if handler is None:
            raise KeyError(f'unknown ingress: {name}')
        refs: list[str] = []
        for event in handler(payload):
            try:
                refs.append(self.publish_event(event).event_ref)
            except Exception as exc:
                refs.append(f'error:{exc}')
        return IngressResult(ingress_name=name, emitted_refs=refs)

    def run_poller(self, name: str, config: dict[str, Any] | None = None) -> PollerRunResult:
        registry, _ = self._snapshot()
        handler = registry.poller_handlers.get(name)
        if handler is None:
            raise KeyError(f'unknown poller: {name}')
        refs: list[str] = []
        for event in handler(config or {}):
            try:
                refs.append(self.publish_event(event).event_ref)
            except Exception as exc:
                refs.append(f'error:{exc}')
        return PollerRunResult(poller_name=name, emitted_refs=refs)

    def sync_schedules(self) -> list[dict[str, Any]]:
        for schedule in self.config.schedules:
            self.db.upsert_schedule(schedule.name, schedule.poller, schedule.interval_seconds, schedule.enabled, schedule.config)
        return self.db.list_schedules()

    def run_due_schedules(self) -> list[dict[str, Any]]:
        due = self.db.due_schedules(self.db.now())
        results: list[dict[str, Any]] = []
        for schedule in due:
            try:
                run = self.run_poller(schedule['poller'], schedule['config'])
                self.db.mark_schedule_run(schedule['name'])
                results.append({'name': schedule['name'], 'poller': schedule['poller'], 'emitted_refs': run.emitted_refs})
            except Exception as exc:
                self.db.mark_schedule_run(schedule['name'])
                results.append({'name': schedule['name'], 'poller': schedule['poller'], 'error': str(exc)})
        return results

    def list_events(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self.db.list_events(kind=kind)

    def list_actions(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self.db.list_actions(kind=kind)

    def list_rules(self) -> list[dict[str, Any]]:
        _, rules = self._snapshot()
        return [rule.model_dump() for rule in rules]

    def list_plugins(self) -> list[str]:
        registry, _ = self._snapshot()
        return list(registry.loaded_plugins)

    def list_pollers(self) -> list[dict[str, Any]]:
        registry, _ = self._snapshot()
        return [definition.model_dump() for definition in registry.poller_definitions.values()]

    def list_ingress(self) -> list[dict[str, Any]]:
        registry, _ = self._snapshot()
        return [definition.model_dump() for definition in registry.ingress_definitions.values()]

    def event_context(self, kind: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
        registry, _ = self._snapshot()
        if kind is not None:
            definition = registry.event_definitions.get(kind)
            if definition is None:
                raise KeyError(f'unknown event kind: {kind}')
            return definition.model_dump()
        return [definition.model_dump() for definition in registry.event_definitions.values()]

    def action_context(self, kind: str | None = None) -> list[dict[str, Any]] | dict[str, Any]:
        registry, _ = self._snapshot()
        if kind is not None:
            definition = registry.action_definitions.get(kind)
            if definition is None:
                raise KeyError(f'unknown action kind: {kind}')
            return definition.model_dump()
        return [definition.model_dump() for definition in registry.action_definitions.values()]


def build_runtime(config: RuntimeFileConfig, database_url: str | Path, mode: str = 'local') -> RuntimeApp:
    db = Database(database_url)
    db.init_schema()
    registry = Registry()
    load_plugins(
        registry,
        config.normalized_plugins(),
        discover_entry_points=config.discover_entry_points,
        entry_point_groups=config.entry_point_groups,
    )
    rules, _ = load_rules(Path(config.rules_dir))
    runtime = RuntimeApp(config=config, db=db, registry=registry, rules=rules, mode=mode)
    runtime.sync_schedules()
    return runtime


def _matches(rule: RuleSpec, event: EventEnvelope) -> bool:
    if not rule.enabled:
        return False
    if not fnmatch(event.kind, rule.match.kind):
        return False
    if rule.match.source is not None and rule.match.source != event.source:
        return False
    for key, expected in rule.match.attrs.items():
        if event.attrs.get(key) != expected:
            return False
    return True


def _validate_payload(context_spec: Any, payload: dict[str, Any]) -> list[str]:
    validate_payload = getattr(context_spec, 'validate_payload', None)
    if callable(validate_payload):
        result = validate_payload(payload)
        return list(result) if isinstance(result, list) else []

    # Compatibility path: accept plugin-local ContextSpec models that expose
    # required/optional field lists but do not implement validate_payload().
    errors: list[str] = []
    required = getattr(context_spec, 'required', []) or []
    optional = getattr(context_spec, 'optional', []) or []

    for field in required:
        name = _field_attr(field, 'name')
        type_name = _field_attr(field, 'type')
        if not isinstance(name, str):
            continue
        if name not in payload:
            errors.append(f'missing required field: {name}')
            continue
        if isinstance(type_name, str) and not _matches_declared_type(payload[name], type_name):
            errors.append(f'invalid type for field {name}: expected {type_name}')

    for field in optional:
        name = _field_attr(field, 'name')
        type_name = _field_attr(field, 'type')
        if not isinstance(name, str) or name not in payload:
            continue
        if isinstance(type_name, str) and not _matches_declared_type(payload[name], type_name):
            errors.append(f'invalid type for field {name}: expected {type_name}')
    return errors


def _field_attr(field: Any, key: str) -> Any:
    if isinstance(field, dict):
        return field.get(key)
    return getattr(field, key, None)


def _matches_declared_type(value: Any, type_name: str) -> bool:
    if type_name == 'string':
        return isinstance(value, str)
    if type_name == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == 'number':
        return (isinstance(value, int) or isinstance(value, float)) and not isinstance(value, bool)
    if type_name == 'boolean':
        return isinstance(value, bool)
    if type_name == 'object':
        return isinstance(value, dict)
    if type_name == 'array':
        return isinstance(value, list)
    if type_name == 'datetime':
        return isinstance(value, str)
    return True
