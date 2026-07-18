from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fnmatch import fnmatch

from .models import EventEnvelope, PublishResult, RuleSpec
from .registry import Registry
from .runtime_actions import ActionRunner
from .runtime_validation import validate_payload
from .store.db import Database


@dataclass
class RuleEngine:
    db: Database
    actions: ActionRunner
    _executor: ThreadPoolExecutor | None = field(default=None, init=False, repr=False)

    def publish_event(self, event: EventEnvelope, registry: Registry, rules: list[RuleSpec]) -> PublishResult:
        definition = registry.event_definitions.get(event.kind)
        if definition is None:
            raise KeyError(f'unknown event kind: {event.kind}')
        errors = validate_payload(definition.yields, event.attrs)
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
            if not self.matches(rule, event):
                continue
            matched_rule_ids.append(rule.id)
            if (
                rule.execution_mode == 'parallel'
                and len(rule.actions) > 1
                and not rule.stop_on_error
            ):
                pool = self.parallel_executor()
                futures = [pool.submit(self.actions.run_chain, action, event, registry) for action in rule.actions]
                first_error: Exception | None = None
                for fut in futures:
                    try:
                        refs, _ = fut.result()
                    except Exception as exc:
                        refs = []
                        if first_error is None:
                            first_error = exc
                    action_refs.extend(refs)
                if first_error is not None:
                    raise first_error
            else:
                for action in rule.actions:
                    refs, ok = self.actions.run_chain(action, event, registry)
                    action_refs.extend(refs)
                    if not ok and rule.stop_on_error:
                        break
            if event.cancel_propagation:
                break
        return PublishResult(event_ref=event_ref, matched_rule_ids=matched_rule_ids, action_refs=action_refs)

    def parallel_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor()
        return self._executor

    @staticmethod
    def matches(rule: RuleSpec, event: EventEnvelope) -> bool:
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
