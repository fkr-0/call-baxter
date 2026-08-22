from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Any

from .models import EventEnvelope, PublishResult, RulePolicyOutcome, RuleSpec
from .registry import Registry
from .runtime_actions import ActionRunner
from .runtime_validation import validate_payload
from .store.db import Database
from .template import render_rule_variables

_MISSING = object()


@dataclass
class RuleEngine:
    db: Database
    actions: ActionRunner
    _executor: ThreadPoolExecutor | None = field(default=None, init=False, repr=False)

    def publish_event(
        self,
        event: EventEnvelope,
        registry: Registry,
        rules: list[RuleSpec],
    ) -> PublishResult:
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
        policy_outcomes: list[RulePolicyOutcome] = []
        conflict_winners: dict[str, str] = {}

        for rule in self.ordered_rules(rules):
            if not self.matches(rule, event):
                continue
            matched_rule_ids.append(rule.id)

            if rule.conflict_group is not None:
                winner = conflict_winners.get(rule.conflict_group)
                if winner is not None:
                    policy_outcomes.append(
                        self._record_policy_outcome(
                            event_ref,
                            rule,
                            'conflict_skipped',
                            {
                                'conflict_group': rule.conflict_group,
                                'winner_rule_id': winner,
                            },
                        )
                    )
                    if event.cancel_propagation:
                        break
                    continue
                conflict_winners[rule.conflict_group] = rule.id

            variables = render_rule_variables(rule.variables, event)
            rate_details: dict[str, Any] | None = None
            if rule.rate_limit is not None:
                raw_key = self.event_attr(event, rule.rate_limit.key_attr)
                if raw_key is _MISSING:
                    policy_outcomes.append(
                        self._record_policy_outcome(
                            event_ref,
                            rule,
                            'rate_limit_key_missing',
                            {'key_attr': rule.rate_limit.key_attr},
                        )
                    )
                    if event.cancel_propagation:
                        break
                    continue
                canonical_key = self.canonical_rate_limit_key(raw_key)
                if canonical_key is None:
                    policy_outcomes.append(
                        self._record_policy_outcome(
                            event_ref,
                            rule,
                            'rate_limit_key_invalid',
                            {
                                'key_attr': rule.rate_limit.key_attr,
                                'value_type': type(raw_key).__name__,
                            },
                        )
                    )
                    if event.cancel_propagation:
                        break
                    continue
                decision = self.db.try_acquire_rule_rate_limit(
                    rule_id=rule.id,
                    key_value=canonical_key,
                    max_count=rule.rate_limit.max_count,
                    window_seconds=rule.rate_limit.window_seconds,
                    now_iso=self.db.now(),
                )
                rate_details = {
                    'key_attr': rule.rate_limit.key_attr,
                    'key_value': canonical_key,
                    'count': decision.count,
                    'limit': decision.limit,
                    'window_start': decision.window_start,
                    'window_seconds': decision.window_seconds,
                }
                if not decision.allowed:
                    policy_outcomes.append(
                        self._record_policy_outcome(
                            event_ref,
                            rule,
                            'rate_limited',
                            rate_details,
                        )
                    )
                    if event.cancel_propagation:
                        break
                    continue

            selected_details: dict[str, Any] = {'priority': rule.priority}
            if rule.conflict_group is not None:
                selected_details['conflict_group'] = rule.conflict_group
            if rate_details is not None:
                selected_details['rate_limit'] = rate_details
            policy_outcomes.append(
                self._record_policy_outcome(
                    event_ref,
                    rule,
                    'selected',
                    selected_details,
                )
            )

            if (
                rule.execution_mode == 'parallel'
                and len(rule.actions) > 1
                and not rule.stop_on_error
            ):
                pool = self.parallel_executor()
                futures = [
                    pool.submit(
                        self.actions.run_chain,
                        action,
                        event,
                        registry,
                        variables,
                    )
                    for action in rule.actions
                ]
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
                    refs, ok = self.actions.run_chain(
                        action,
                        event,
                        registry,
                        variables,
                    )
                    action_refs.extend(refs)
                    if not ok and rule.stop_on_error:
                        break
            if event.cancel_propagation:
                break
        return PublishResult(
            event_ref=event_ref,
            matched_rule_ids=matched_rule_ids,
            action_refs=action_refs,
            policy_outcomes=policy_outcomes,
        )

    def _record_policy_outcome(
        self,
        event_ref: str,
        rule: RuleSpec,
        outcome: str,
        details: dict[str, Any],
    ) -> RulePolicyOutcome:
        policy = RulePolicyOutcome(
            rule_id=rule.id,
            outcome=outcome,  # type: ignore[arg-type]
            details=details,
        )
        self.db.record_rule_policy_outcome(
            event_ref=event_ref,
            rule_id=rule.id,
            outcome=policy.outcome,
            details=details,
        )
        return policy

    def parallel_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor()
        return self._executor

    @staticmethod
    def ordered_rules(rules: list[RuleSpec]) -> list[RuleSpec]:
        """Order rules by descending priority, then stable lexical rule id."""
        return sorted(rules, key=lambda rule: (-rule.priority, rule.id))

    @staticmethod
    def event_attr(event: EventEnvelope, path: str) -> Any:
        current: Any = event.attrs
        for part in path.split('.'):
            if not isinstance(current, dict) or part not in current:
                return _MISSING
            current = current[part]
        return current

    @staticmethod
    def canonical_rate_limit_key(value: Any) -> str | None:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, int):
            return f'int:{value}'
        if isinstance(value, str) and value:
            return f'str:{value}'
        return None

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
