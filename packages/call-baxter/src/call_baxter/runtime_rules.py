from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Any, Iterator, Literal

from .models import (
    EventEnvelope,
    PolicyDecisionInput,
    PolicyRateLimitDecisionInput,
    PublishResult,
    RulePolicyOutcome,
    RuleSpec,
    SimulatedRuleSelection,
)
from .registry import Registry
from .rules import ordered_rule_specs, rule_set_fingerprint
from .runtime_actions import ActionRunner
from .runtime_validation import validate_payload
from .store.db import Database, RateLimitSnapshot
from .template import render_rule_variables

_MISSING = object()
POLICY_EVALUATOR_VERSION = 'policy-evaluator/1'


@dataclass(frozen=True)
class _PolicyDecision:
    rule: RuleSpec
    outcome: RulePolicyOutcome
    variables: dict[str, Any] | None = None
    decision_input: PolicyDecisionInput | None = None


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

        received_at = self.db.now()
        event_ref = self.db.record_event(
            source=event.source,
            kind=event.kind,
            subject_ref=event.subject_ref,
            occurred_at=event.occurred_at.isoformat(),
            attrs=event.attrs,
            raw_ref=event.raw_ref,
            trace_id=event.trace_id,
            cancel_propagation=event.cancel_propagation,
            rule_set_fingerprint=rule_set_fingerprint(rules),
            policy_evaluator_version=POLICY_EVALUATOR_VERSION,
            received_at=received_at,
        )
        matched_rule_ids: list[str] = []
        action_refs: list[str] = []
        policy_outcomes: list[RulePolicyOutcome] = []
        for decision in self._evaluate_policy(
            event,
            rules,
            rate_limit_mode='consume',
            now_iso=received_at,
        ):
            rule = decision.rule
            matched_rule_ids.append(rule.id)
            policy_outcomes.append(
                self._record_policy_outcome(
                    event_ref,
                    decision.outcome,
                    decision.decision_input,
                )
            )
            if decision.outcome.outcome != 'selected':
                continue
            variables = decision.variables or {}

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
                        event_ref,
                        rule.id,
                        action_index,
                    )
                    for action_index, action in enumerate(rule.actions)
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
                for action_index, action in enumerate(rule.actions):
                    refs, ok = self.actions.run_chain(
                        action,
                        event,
                        registry,
                        variables,
                        event_ref,
                        rule.id,
                        action_index,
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

    def simulate_policy(
        self,
        event: EventEnvelope,
        rules: list[RuleSpec],
        *,
        now_iso: str,
        rate_limit_snapshot: RateLimitSnapshot,
    ) -> tuple[list[str], list[RulePolicyOutcome], list[SimulatedRuleSelection]]:
        matched_rule_ids: list[str] = []
        policy_outcomes: list[RulePolicyOutcome] = []
        selected_rules: list[SimulatedRuleSelection] = []
        for decision in self._evaluate_policy(
            event,
            rules,
            rate_limit_mode='inspect',
            now_iso=now_iso,
            rate_limit_snapshot=rate_limit_snapshot,
        ):
            matched_rule_ids.append(decision.rule.id)
            policy_outcomes.append(decision.outcome)
            if decision.outcome.outcome == 'selected':
                selected_rules.append(
                    SimulatedRuleSelection(
                        rule_id=decision.rule.id,
                        action_kinds=[action.kind for action in decision.rule.actions],
                    )
                )
        return matched_rule_ids, policy_outcomes, selected_rules

    def _evaluate_policy(
        self,
        event: EventEnvelope,
        rules: list[RuleSpec],
        *,
        rate_limit_mode: Literal['consume', 'inspect'],
        now_iso: str,
        rate_limit_snapshot: RateLimitSnapshot | None = None,
    ) -> Iterator[_PolicyDecision]:
        conflict_winners: dict[str, str] = {}
        for rule in self.ordered_rules(rules):
            if not self.matches(rule, event):
                continue

            if rule.conflict_group is not None:
                winner = conflict_winners.get(rule.conflict_group)
                if winner is not None:
                    yield _PolicyDecision(
                        rule=rule,
                        outcome=self._policy_outcome(
                            rule,
                            'conflict_skipped',
                            {
                                'conflict_group': rule.conflict_group,
                                'winner_rule_id': winner,
                            },
                        ),
                    )
                    if event.cancel_propagation:
                        break
                    continue
                conflict_winners[rule.conflict_group] = rule.id

            variables = render_rule_variables(rule.variables, event)
            rate_details: dict[str, Any] | None = None
            rate_input: PolicyRateLimitDecisionInput | None = None
            if rule.rate_limit is not None:
                raw_key = self.event_attr(event, rule.rate_limit.key_attr)
                if raw_key is _MISSING:
                    yield _PolicyDecision(
                        rule=rule,
                        outcome=self._policy_outcome(
                            rule,
                            'rate_limit_key_missing',
                            {'key_attr': rule.rate_limit.key_attr},
                        ),
                    )
                    if event.cancel_propagation:
                        break
                    continue
                canonical_key = self.canonical_rate_limit_key(raw_key)
                if canonical_key is None:
                    yield _PolicyDecision(
                        rule=rule,
                        outcome=self._policy_outcome(
                            rule,
                            'rate_limit_key_invalid',
                            {
                                'key_attr': rule.rate_limit.key_attr,
                                'value_type': type(raw_key).__name__,
                            },
                        ),
                    )
                    if event.cancel_propagation:
                        break
                    continue
                if rate_limit_mode == 'consume':
                    rate_decision = self.db.try_acquire_rule_rate_limit(
                        rule_id=rule.id,
                        key_value=canonical_key,
                        max_count=rule.rate_limit.max_count,
                        window_seconds=rule.rate_limit.window_seconds,
                        now_iso=now_iso,
                    )
                else:
                    if rate_limit_snapshot is None:
                        raise RuntimeError('simulation requires a rate-limit snapshot')
                    rate_decision = self.db.inspect_rule_rate_limit_snapshot(
                        rate_limit_snapshot,
                        rule_id=rule.id,
                        key_value=canonical_key,
                        max_count=rule.rate_limit.max_count,
                        window_seconds=rule.rate_limit.window_seconds,
                        now_iso=now_iso,
                    )
                rate_details = {
                    'key_attr': rule.rate_limit.key_attr,
                    'key_value': canonical_key,
                    'count_before': rate_decision.count_before,
                    'count': rate_decision.count,
                    'limit': rate_decision.limit,
                    'window_start': rate_decision.window_start,
                    'window_seconds': rate_decision.window_seconds,
                }
                rate_input = PolicyRateLimitDecisionInput(
                    key_attr=rule.rate_limit.key_attr,
                    key_value=canonical_key,
                    window_start=rate_decision.window_start,
                    count_before=rate_decision.count_before,
                    limit=rate_decision.limit,
                    window_seconds=rate_decision.window_seconds,
                )
                if not rate_decision.allowed:
                    yield _PolicyDecision(
                        rule=rule,
                        outcome=self._policy_outcome(rule, 'rate_limited', rate_details),
                        decision_input=PolicyDecisionInput(
                            evaluator_version=POLICY_EVALUATOR_VERSION,
                            rate_limit=rate_input,
                        ),
                    )
                    if event.cancel_propagation:
                        break
                    continue

            selected_details: dict[str, Any] = {'priority': rule.priority}
            if rule.conflict_group is not None:
                selected_details['conflict_group'] = rule.conflict_group
            if rate_details is not None:
                selected_details['rate_limit'] = rate_details
            yield _PolicyDecision(
                rule=rule,
                outcome=self._policy_outcome(rule, 'selected', selected_details),
                variables=variables,
                decision_input=PolicyDecisionInput(
                    evaluator_version=POLICY_EVALUATOR_VERSION,
                    rate_limit=rate_input,
                ),
            )
            if event.cancel_propagation:
                break

    @staticmethod
    def _policy_outcome(
        rule: RuleSpec,
        outcome: str,
        details: dict[str, Any],
    ) -> RulePolicyOutcome:
        return RulePolicyOutcome(
            rule_id=rule.id,
            outcome=outcome,  # type: ignore[arg-type]
            details=details,
        )

    def _record_policy_outcome(
        self,
        event_ref: str,
        policy: RulePolicyOutcome,
        decision_input: PolicyDecisionInput | None,
    ) -> RulePolicyOutcome:
        evidence = decision_input or PolicyDecisionInput(
            evaluator_version=POLICY_EVALUATOR_VERSION
        )
        self.db.record_rule_policy_outcome(
            event_ref=event_ref,
            rule_id=policy.rule_id,
            outcome=policy.outcome,
            details=policy.details,
            decision_input=evidence.model_dump(mode='json'),
        )
        return policy

    def parallel_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor()
        return self._executor

    @staticmethod
    def ordered_rules(rules: list[RuleSpec]) -> list[RuleSpec]:
        """Order rules by descending priority, then stable lexical rule id."""
        return ordered_rule_specs(rules)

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
