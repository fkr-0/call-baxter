from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import (
    EventEnvelope,
    PolicyDecisionInput,
    PolicyReplayResult,
    PolicySimulationResult,
    RulePolicyOutcome,
)
from .rules import rule_set_fingerprint
from .runtime_rules import POLICY_EVALUATOR_VERSION, RuleEngine
from .runtime_state import RuntimeState
from .store.db import Database


_HISTORICAL_REPLAY_BLOCKER = (
    'this endpoint intentionally simulates current policy against the current limiter snapshot; '
    'use historical replay for recorded policy evidence when it is complete'
)
_ACTION_REPLAY_BLOCKERS = [
    'durable action idempotency keys are not recorded',
    'authorization snapshots for the original action decision are not recorded',
    'executor-specific side-effect and retry guarantees are not defined',
]


@dataclass
class PolicyReadService:
    """Read-only policy audit and simulation service outside the RuntimeApp facade."""

    db: Database
    state: RuntimeState
    rules: RuleEngine

    def list_outcomes(
        self,
        *,
        event_ref: str | None = None,
        rule_id: str | None = None,
        outcome: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        rows = self.db.list_rule_policy_outcomes(
            event_ref,
            rule_id=rule_id,
            outcome=outcome,
            limit=limit,
        )
        events: dict[str, dict[str, Any] | None] = {}
        actions: dict[tuple[str, str], list[dict[str, Any]]] = {}
        items: list[dict[str, Any]] = []
        for row in rows:
            ref = str(row['event_ref'])
            if ref not in events:
                events[ref] = self.db.get_event(ref)
            action_key = (ref, str(row['rule_id']))
            if action_key not in actions:
                actions[action_key] = self.db.list_actions(
                    event_ref=ref,
                    rule_id=str(row['rule_id']),
                    limit=limit,
                )
            event = events[ref]
            event_summary = None
            if event is not None:
                event_summary = {
                    'ref': event['ref'],
                    'source': event['source'],
                    'kind': event['kind'],
                    'occurred_at': event['occurred_at'],
                    'received_at': event['received_at'],
                    'rule_set_fingerprint': event['rule_set_fingerprint'],
                    'policy_evaluator_version': event['policy_evaluator_version'],
                }
            items.append(
                {
                    **row,
                    'event': event_summary,
                    'actions': actions[action_key],
                }
            )
        return {
            'items': items,
            'semantics': {
                'selected': 'policy_admission_only',
                'action_status': 'execution_result',
                'action_attribution': 'exact_selected_rule_only; legacy NULL attribution is excluded',
            },
        }

    def simulate_event(self, event_ref: str) -> PolicySimulationResult:
        stored, rate_limit_snapshot, recorded_rows = self.db.policy_simulation_snapshot(event_ref)
        if stored is None:
            raise KeyError(f'unknown event: {event_ref}')
        event = self._stored_event(stored)
        _, active_rules = self.state.snapshot()
        active_fingerprint = rule_set_fingerprint(active_rules)
        recorded_fingerprint = stored['rule_set_fingerprint']
        if recorded_fingerprint is None:
            provenance_status = 'legacy_unknown'
        elif recorded_fingerprint == active_fingerprint:
            provenance_status = 'known_same'
        else:
            provenance_status = 'known_changed'

        matched, outcomes, selected = self.rules.simulate_policy(
            event,
            active_rules,
            now_iso=str(stored['received_at']),
            rate_limit_snapshot=rate_limit_snapshot,
        )
        recorded = self._recorded_outcomes(recorded_rows)
        return PolicySimulationResult(
            event_ref=event_ref,
            recorded_rule_set_fingerprint=recorded_fingerprint,
            active_rule_set_fingerprint=active_fingerprint,
            recorded_evaluator_version=stored['policy_evaluator_version'],
            provenance_status=provenance_status,  # type: ignore[arg-type]
            historical_replay_blocker=_HISTORICAL_REPLAY_BLOCKER,
            matched_rule_ids=matched,
            policy_outcomes=outcomes,
            recorded_policy_outcomes=recorded,
            recorded_outcomes_match=self._outcomes_equal(recorded, outcomes),
            selected_rules=selected,
        )

    def replay_event(self, event_ref: str) -> PolicyReplayResult:
        stored, recorded_rows = self.db.policy_replay_snapshot(event_ref)
        if stored is None:
            raise KeyError(f'unknown event: {event_ref}')
        event = self._stored_event(stored)
        _, active_rules = self.state.snapshot()
        active_fingerprint = rule_set_fingerprint(active_rules)
        recorded_fingerprint = stored['rule_set_fingerprint']
        recorded_version = stored['policy_evaluator_version']
        recorded = self._recorded_outcomes(recorded_rows)

        def blocked(classification: str, blocker: str) -> PolicyReplayResult:
            return PolicyReplayResult(
                event_ref=event_ref,
                replay_classification=classification,  # type: ignore[arg-type]
                recorded_rule_set_fingerprint=recorded_fingerprint,
                active_rule_set_fingerprint=active_fingerprint,
                recorded_evaluator_version=recorded_version,
                supported_evaluator_version=POLICY_EVALUATOR_VERSION,
                replay_blocker=blocker,
                recorded_policy_outcomes=recorded,
                action_replay_blockers=_ACTION_REPLAY_BLOCKERS,
            )

        if recorded_fingerprint is None or recorded_version is None:
            return blocked(
                'legacy_unknown',
                'legacy event lacks a recorded rule-set fingerprint or evaluator version',
            )
        if recorded_fingerprint != active_fingerprint:
            return blocked(
                'known_changed',
                'recorded rule-set fingerprint does not match the active rule set',
            )
        if recorded_version != POLICY_EVALUATOR_VERSION:
            return blocked(
                'unsupported_evaluator',
                f'unsupported recorded evaluator version: {recorded_version}',
            )
        if not recorded_rows:
            return blocked('incomplete_evidence', 'no recorded policy decisions exist for the event')

        active_by_id = {rule.id: rule for rule in active_rules}
        replay_snapshot: dict[tuple[str, str], tuple[str, int]] = {}
        for row in recorded_rows:
            raw_input = row.get('decision_input')
            if raw_input is None:
                return blocked('incomplete_evidence', 'a recorded policy decision lacks decision input')
            try:
                decision_input = PolicyDecisionInput.model_validate(raw_input)
            except Exception:
                return blocked('incomplete_evidence', 'recorded policy decision input is invalid')
            if decision_input.evaluator_version != recorded_version:
                return blocked(
                    'incomplete_evidence',
                    'recorded policy decision evaluator version is inconsistent with the event',
                )
            rule_id = str(row['rule_id'])
            rule = active_by_id.get(rule_id)
            if rule is None:
                return blocked('incomplete_evidence', f'recorded rule is absent: {rule_id}')
            rate = decision_input.rate_limit
            if row['outcome'] in {'selected', 'rate_limited'} and rule.rate_limit is not None:
                if rate is None:
                    return blocked(
                        'incomplete_evidence',
                        f'rate-limit decision input is missing for rule: {rule_id}',
                    )
                raw_key = self.rules.event_attr(event, rule.rate_limit.key_attr)
                expected_key = self.rules.canonical_rate_limit_key(raw_key)
                _, expected_window, _ = self.db._rule_rate_limit_window(
                    window_seconds=rule.rate_limit.window_seconds,
                    now_iso=str(stored['received_at']),
                )
                if (
                    expected_key is None
                    or rate.key_attr != rule.rate_limit.key_attr
                    or rate.key_value != expected_key
                    or rate.limit != rule.rate_limit.max_count
                    or rate.window_seconds != rule.rate_limit.window_seconds
                    or rate.window_start != expected_window
                ):
                    return blocked(
                        'incomplete_evidence',
                        f'rate-limit decision input is inconsistent for rule: {rule_id}',
                    )
                replay_snapshot[(rule_id, rate.key_value)] = (
                    rate.window_start,
                    rate.count_before,
                )
            elif rate is not None:
                return blocked(
                    'incomplete_evidence',
                    f'unexpected rate-limit decision input for rule outcome: {rule_id}',
                )

        matched, replayed, selected = self.rules.simulate_policy(
            event,
            active_rules,
            now_iso=str(stored['received_at']),
            rate_limit_snapshot=replay_snapshot,
        )
        if matched != [str(row['rule_id']) for row in recorded_rows]:
            return blocked(
                'incomplete_evidence',
                'recorded policy decision sequence is incomplete or inconsistent',
            )
        return PolicyReplayResult(
            historical_replay=True,
            replay_classification='historical_replay',
            event_ref=event_ref,
            recorded_rule_set_fingerprint=recorded_fingerprint,
            active_rule_set_fingerprint=active_fingerprint,
            recorded_evaluator_version=recorded_version,
            supported_evaluator_version=POLICY_EVALUATOR_VERSION,
            recorded_policy_outcomes=recorded,
            replayed_policy_outcomes=replayed,
            outcomes_match=self._outcomes_equal(recorded, replayed),
            selected_rules=selected,
            action_replay_blockers=_ACTION_REPLAY_BLOCKERS,
        )

    @staticmethod
    def _stored_event(stored: dict[str, Any]) -> EventEnvelope:
        return EventEnvelope.model_validate(
            {
                'source': stored['source'],
                'kind': stored['kind'],
                'subject_ref': stored['subject_ref'],
                'occurred_at': stored['occurred_at'],
                'attrs': stored['attrs'],
                'raw_ref': stored['raw_ref'],
                'trace_id': stored['trace_id'],
                'cancel_propagation': stored['cancel_propagation'],
            }
        )

    @staticmethod
    def _recorded_outcomes(rows: list[dict[str, Any]]) -> list[RulePolicyOutcome]:
        return [
            RulePolicyOutcome.model_validate(
                {
                    'rule_id': row['rule_id'],
                    'outcome': row['outcome'],
                    'details': row['details'],
                }
            )
            for row in rows
        ]

    @staticmethod
    def _outcomes_equal(
        left: list[RulePolicyOutcome],
        right: list[RulePolicyOutcome],
    ) -> bool:
        return [item.model_dump(mode='json') for item in left] == [
            item.model_dump(mode='json') for item in right
        ]
