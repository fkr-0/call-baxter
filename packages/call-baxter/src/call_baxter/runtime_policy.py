from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import EventEnvelope, PolicySimulationResult
from .rules import rule_set_fingerprint
from .runtime_rules import RuleEngine
from .runtime_state import RuntimeState
from .store.db import Database


_HISTORICAL_REPLAY_BLOCKER = (
    'durable rate-limit storage retains only the current fixed-window bucket; '
    'historical bucket state is not versioned, so this result is a current-policy simulation'
)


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
        actions: dict[str, list[dict[str, Any]]] = {}
        items: list[dict[str, Any]] = []
        for row in rows:
            ref = str(row['event_ref'])
            if ref not in events:
                events[ref] = self.db.get_event(ref)
                actions[ref] = self.db.list_actions(event_ref=ref, limit=limit)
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
                }
            items.append(
                {
                    **row,
                    'event': event_summary,
                    'actions': actions[ref],
                }
            )
        return {
            'items': items,
            'semantics': {
                'selected': 'policy_admission_only',
                'action_status': 'execution_result',
            },
        }

    def simulate_event(self, event_ref: str) -> PolicySimulationResult:
        stored, rate_limit_snapshot = self.db.policy_simulation_snapshot(event_ref)
        if stored is None:
            raise KeyError(f'unknown event: {event_ref}')
        event = EventEnvelope.model_validate(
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
        return PolicySimulationResult(
            event_ref=event_ref,
            recorded_rule_set_fingerprint=recorded_fingerprint,
            active_rule_set_fingerprint=active_fingerprint,
            provenance_status=provenance_status,  # type: ignore[arg-type]
            historical_replay_blocker=_HISTORICAL_REPLAY_BLOCKER,
            matched_rule_ids=matched,
            policy_outcomes=outcomes,
            selected_rules=selected,
        )
