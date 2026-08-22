from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import (
    ActionExecutionContract,
    ActionExecutionProvenance,
    ActionReplayChainEligibility,
    ActionReplayEligibilityItem,
    ActionReplayEligibilityResult,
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

    def action_replay_eligibility(
        self,
        event_ref: str,
        *,
        limit: int = 100,
    ) -> ActionReplayEligibilityResult:
        """Audit replay prerequisites for recorded selected action chains.

        This is deliberately analysis-only: it reads the same durable policy evidence
        as historical replay plus recorded action provenance. It never invokes an
        executor, inserts actions, mutates limiter buckets, or contacts a plugin.
        """
        if not 1 <= limit <= 500:
            raise ValueError('action replay eligibility limit must be between 1 and 500')

        replay = self.replay_event(event_ref)
        stored = self.db.get_event(event_ref)
        if stored is None:
            raise KeyError(f'unknown event: {event_ref}')

        registry, active_rules = self.state.snapshot()
        analysis_blockers: list[str] = []
        policy_eligible = replay.historical_replay and replay.outcomes_match is True
        if not policy_eligible:
            analysis_blockers.append('historical_policy_replay_not_eligible')
        if rule_set_fingerprint(active_rules) != replay.active_rule_set_fingerprint:
            analysis_blockers.append('active_runtime_changed_during_eligibility_analysis')
            policy_eligible = False

        selected_rule_ids = [
            item.rule_id
            for item in replay.recorded_policy_outcomes
            if item.outcome == 'selected'
        ]
        remaining = limit
        truncated = False
        chains: list[ActionReplayChainEligibility] = []

        for rule_id in selected_rule_ids:
            count_row = self.db.query_one(
                'SELECT COUNT(*) AS count FROM actions WHERE event_ref = ? AND rule_id = ?',
                (event_ref, rule_id),
            )
            total_for_rule = int(count_row['count']) if count_row is not None else 0
            if total_for_rule == 0:
                analysis_blockers.append(f'selected_rule_action_evidence_missing:{rule_id}')
                policy_eligible = False
                continue
            if remaining <= 0:
                truncated = True
                continue
            take = min(remaining, total_for_rule)
            action_rows = self.db.list_actions(
                event_ref=event_ref,
                rule_id=rule_id,
                limit=take,
            )
            remaining -= len(action_rows)
            if len(action_rows) < total_for_rule:
                truncated = True

            grouped: dict[str, list[dict[str, Any]]] = {}
            for action in action_rows:
                chain_ref = str(action.get('action_chain_ref') or action['ref'])
                grouped.setdefault(chain_ref, []).append(action)

            for chain_ref, action_group in grouped.items():
                items = [
                    self._action_eligibility_item(
                        action,
                        stored=stored,
                        registry_contracts=registry.action_execution_contracts,
                        policy_eligible=policy_eligible,
                    )
                    for action in action_group
                ]
                chain_blockers = self._ordered_unique(
                    blocker for item in items for blocker in item.blockers
                )
                chains.append(
                    ActionReplayChainEligibility(
                        rule_id=rule_id,
                        action_chain_ref=chain_ref,
                        rule_action_index=action_group[0].get('rule_action_index'),
                        eligible=not chain_blockers,
                        blockers=chain_blockers,
                        actions=items,
                    )
                )

        if truncated:
            analysis_blockers.append('bounded_action_evidence_incomplete')

        eligible_count = sum(1 for chain in chains if chain.eligible)
        all_eligible = (
            policy_eligible
            and not truncated
            and bool(chains)
            and eligible_count == len(chains)
            and not analysis_blockers
        )
        return ActionReplayEligibilityResult(
            event_ref=event_ref,
            historical_policy_replay=replay.historical_replay,
            policy_replay_classification=replay.replay_classification,
            policy_outcomes_match=replay.outcomes_match,
            selected_chain_count=len(chains),
            eligible_chain_count=eligible_count,
            all_selected_chains_eligible=all_eligible,
            truncated=truncated,
            blockers=self._ordered_unique(analysis_blockers),
            chains=chains,
        )

    @classmethod
    def _action_eligibility_item(
        cls,
        action: dict[str, Any],
        *,
        stored: dict[str, Any],
        registry_contracts: dict[str, ActionExecutionContract],
        policy_eligible: bool,
    ) -> ActionReplayEligibilityItem:
        blockers: list[str] = []
        if not policy_eligible:
            blockers.append('historical_policy_replay_not_eligible')

        raw_provenance = action.get('execution_provenance')
        if raw_provenance is None:
            return ActionReplayEligibilityItem(
                ref=str(action['ref']),
                kind=str(action['kind']),
                action_chain_ref=action.get('action_chain_ref'),
                rule_id=action.get('rule_id'),
                rule_action_index=action.get('rule_action_index'),
                blockers=['execution_provenance_missing'] if policy_eligible else cls._ordered_unique(
                    [*blockers, 'execution_provenance_missing']
                ),
            )

        try:
            provenance = ActionExecutionProvenance.model_validate(raw_provenance)
        except Exception:
            return ActionReplayEligibilityItem(
                ref=str(action['ref']),
                kind=str(action['kind']),
                action_chain_ref=action.get('action_chain_ref'),
                rule_id=action.get('rule_id'),
                rule_action_index=action.get('rule_action_index'),
                blockers=cls._ordered_unique(
                    [*blockers, 'execution_provenance_invalid_or_unsupported']
                ),
            )

        authorization = provenance.authorization
        if (
            authorization.event_ref != action.get('event_ref')
            or authorization.rule_id != action.get('rule_id')
            or authorization.rule_set_fingerprint != stored.get('rule_set_fingerprint')
            or authorization.policy_evaluator_version
            != stored.get('policy_evaluator_version')
            or authorization.executor_authorization_scope
            != provenance.executor_contract.authorization_scope
        ):
            blockers.append('authorization_context_mismatch')

        active_contract = registry_contracts.get(str(action['kind']))
        if active_contract is None:
            blockers.append('executor_contract_unknown')
        else:
            if active_contract != provenance.executor_contract:
                blockers.append('executor_contract_changed')
            blockers.extend(cls._executor_contract_blockers(active_contract, provenance))

        return ActionReplayEligibilityItem(
            ref=str(action['ref']),
            kind=str(action['kind']),
            action_chain_ref=action.get('action_chain_ref'),
            rule_id=action.get('rule_id'),
            rule_action_index=action.get('rule_action_index'),
            eligible=not blockers,
            blockers=cls._ordered_unique(blockers),
            provenance_version=provenance.version,
            authorization=authorization,
            recorded_executor_contract=provenance.executor_contract,
            active_executor_contract=active_contract,
            idempotency_identity=provenance.idempotency_identity,
        )

    @staticmethod
    def _executor_contract_blockers(
        contract: ActionExecutionContract,
        provenance: ActionExecutionProvenance,
    ) -> list[str]:
        blockers: list[str] = []
        safety = contract.replay_safety
        if safety == 'unknown':
            blockers.append('executor_replay_safety_unknown')
        elif safety == 'non_idempotent':
            blockers.append('executor_non_idempotent')
        elif safety == 'pure_read_only':
            if (
                contract.side_effect_scope != 'none'
                or contract.idempotency != 'not_required'
                or contract.retry_safety != 'safe'
            ):
                blockers.append('executor_contract_inconsistent')
        elif safety == 'locally_idempotent':
            if (
                contract.side_effect_scope != 'local'
                or contract.idempotency != 'local_durable_key'
                or contract.retry_safety != 'safe'
            ):
                blockers.append('executor_contract_inconsistent')
            if provenance.idempotency_identity is None:
                blockers.append('durable_idempotency_identity_missing')
        elif safety == 'externally_idempotent':
            if (
                contract.side_effect_scope != 'external'
                or contract.idempotency != 'external_durable_key'
                or contract.retry_safety != 'safe'
            ):
                blockers.append('executor_contract_inconsistent')
            if provenance.idempotency_identity is None:
                blockers.append('durable_idempotency_identity_missing')

        if contract.idempotency == 'unsupported':
            blockers.append('executor_idempotency_unsupported')
        if contract.retry_safety == 'unsafe':
            blockers.append('executor_retry_unsafe')
        if contract.authorization_scope in {'runtime_local', 'runtime_external', 'unknown'}:
            if provenance.authorization.executor_authorization_identity is None:
                blockers.append('executor_authorization_identity_not_recorded')
        return blockers

    @staticmethod
    def _ordered_unique(values: Any) -> list[str]:
        return list(dict.fromkeys(str(value) for value in values))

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
