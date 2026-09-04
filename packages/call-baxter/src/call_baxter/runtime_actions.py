from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from .models import (
    ActionAuthorizationContext,
    ActionExecutionProvenance,
    ActionInvocation,
    ActionResult,
    EventEnvelope,
)
from .registry import Registry
from .runtime_validation import validate_payload
from .store.db import Database
from .template import render_payload


_log = logging.getLogger(__name__)


@dataclass
class ActionRunner:
    db: Database
    runtime_context: Any

    def run_chain(
        self,
        action: ActionInvocation,
        event: EventEnvelope,
        registry: Registry,
        variables: dict[str, Any] | None = None,
        event_ref: str | None = None,
        rule_id: str | None = None,
        rule_action_index: int | None = None,
    ) -> tuple[list[str], bool]:
        return self._run_chain(
            action,
            event,
            registry,
            variables=variables,
            event_ref=event_ref,
            rule_id=rule_id,
            action_chain_ref=None,
            rule_action_index=rule_action_index,
            parent_result=None,
        )

    def _run_chain(
        self,
        action: ActionInvocation,
        event: EventEnvelope,
        registry: Registry,
        *,
        variables: dict[str, Any] | None,
        event_ref: str | None,
        rule_id: str | None,
        action_chain_ref: str | None,
        rule_action_index: int | None,
        parent_result: ActionResult | None,
    ) -> tuple[list[str], bool]:
        refs: list[str] = []
        rendered = action.model_copy(
            update={
                'args': render_payload(
                    action.args,
                    event,
                    parent_result,
                    variables=variables,
                )
            }
        )
        action_ref, result = self.execute(
            rendered,
            event=event,
            registry=registry,
            event_ref=event_ref,
            rule_id=rule_id,
            action_chain_ref=action_chain_ref,
            rule_action_index=rule_action_index,
        )
        refs.append(action_ref)
        chain_ok = result.ok
        chain_root = action_chain_ref or (action_ref if rule_id is not None else None)
        for follow_up in (rendered.on_success if result.ok else rendered.on_error):
            follow_refs, follow_ok = self._run_chain(
                follow_up,
                event,
                registry,
                variables=variables,
                event_ref=event_ref,
                rule_id=rule_id,
                action_chain_ref=chain_root,
                rule_action_index=rule_action_index,
                parent_result=result,
            )
            refs.extend(follow_refs)
            chain_ok = chain_ok and follow_ok
        return refs, chain_ok

    def execute(
        self,
        action: ActionInvocation,
        event: EventEnvelope | None,
        registry: Registry,
        *,
        event_ref: str | None = None,
        rule_id: str | None = None,
        action_chain_ref: str | None = None,
        rule_action_index: int | None = None,
    ) -> tuple[str, ActionResult]:
        definition = registry.action_definitions.get(action.kind)
        if definition is None:
            raise KeyError(f'unknown action kind: {action.kind}')
        errors = validate_payload(definition.expects, action.args)
        if errors:
            raise ValueError('; '.join(errors))
        execution_provenance = self._execution_provenance(
            action.kind,
            event_ref=event_ref,
            rule_id=rule_id,
            registry=registry,
        )
        action_ref = self.db.record_action(
            action.kind,
            action.subject_ref or (event.subject_ref if event else None),
            action.args,
            event_ref=event_ref,
            rule_id=rule_id,
            action_chain_ref=action_chain_ref,
            rule_action_index=rule_action_index,
            execution_provenance=execution_provenance,
        )
        executor = registry.action_executors.get(action.kind)
        if executor is None:
            result = ActionResult(ok=True, code='dry-run', message='no executor registered', outputs={'action_ref': action_ref})
        else:
            try:
                raw_result = executor(action, self.runtime_context)
                result = (
                    raw_result
                    if isinstance(raw_result, ActionResult)
                    else ActionResult.model_validate(raw_result)
                )
            except Exception as exc:
                result = ActionResult(
                    ok=False,
                    code='executor-error',
                    message=f'{type(exc).__name__}: {exc}',
                )
        self.db.finish_action(action_ref, 'ok' if result.ok else 'error', result.model_dump(), None if result.ok else result.message)
        reason = result.outputs.get('reason') if isinstance(result.outputs, dict) else None
        _log.log(
            logging.WARNING if not result.ok else logging.INFO,
            "Action completed: ref=%s kind=%s status=%s code=%s event_ref=%s rule_id=%s reason=%s",
            action_ref,
            action.kind,
            'ok' if result.ok else 'error',
            result.code,
            event_ref or '-',
            rule_id or '-',
            reason or '-',
        )
        return action_ref, result

    def _execution_provenance(
        self,
        action_kind: str,
        *,
        event_ref: str | None,
        rule_id: str | None,
        registry: Registry,
    ) -> dict[str, Any] | None:
        if event_ref is None or rule_id is None:
            return None
        stored = self.db.get_event(event_ref)
        if stored is None:
            return None
        fingerprint = stored.get('rule_set_fingerprint')
        evaluator_version = stored.get('policy_evaluator_version')
        if not isinstance(fingerprint, str) or not isinstance(evaluator_version, str):
            return None
        contract = registry.action_execution_contracts.get(action_kind)
        if contract is None:
            return None
        provenance = ActionExecutionProvenance(
            authorization=ActionAuthorizationContext(
                event_ref=event_ref,
                rule_id=rule_id,
                rule_set_fingerprint=fingerprint,
                policy_evaluator_version=evaluator_version,
                executor_authorization_scope=contract.authorization_scope,
                executor_authorization_identity=(
                    registry.action_executor_authorization_identities.get(action_kind)
                ),
            ),
            executor_contract=contract,
            idempotency_identity=None,
        )
        return provenance.model_dump(mode='json')
