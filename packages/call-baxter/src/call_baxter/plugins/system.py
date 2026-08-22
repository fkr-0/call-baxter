from __future__ import annotations

from datetime import datetime, timezone

from ..context import ContextFieldSpec, ContextSpec
from ..models import ActionDefinition, ActionExecutionContract, ActionInvocation, ActionResult, EventDefinition, EventEnvelope, PollerDefinition
from ..registry import Registry


def register(registry: Registry) -> None:
    registry.add_event_type(
        EventDefinition(
            kind='system.heartbeat',
            description='Simple heartbeat event for scheduler and wiring tests',
            yields=ContextSpec(
                required=[ContextFieldSpec(name='message', type='string', description='Heartbeat note')],
                optional=[],
            ),
        )
    )
    registry.add_action_type(
        ActionDefinition(
            kind='log.write',
            description='Write a structured log line to the action result only',
            expects=ContextSpec(
                required=[ContextFieldSpec(name='message', type='string', description='Log message')],
                optional=[],
            ),
        ),
        executor=_exec_log_write,
        execution_contract=ActionExecutionContract(
            replay_safety='pure_read_only',
            side_effect_scope='none',
            authorization_scope='selected_rule_policy',
            idempotency='not_required',
            retry_safety='safe',
        ),
    )
    registry.add_poller(
        PollerDefinition(name='system.heartbeat', description='Emit a single heartbeat event'),
        _poll_heartbeat,
    )


def _exec_log_write(action: ActionInvocation, _runtime: object) -> ActionResult:
    return ActionResult(ok=True, code='logged', message=str(action.args['message']), outputs={'logged': True})


def _poll_heartbeat(config: dict[str, object]) -> list[EventEnvelope]:
    return [
        EventEnvelope(
            source='system',
            kind='system.heartbeat',
            subject_ref=None,
            occurred_at=datetime.now(timezone.utc),
            attrs={'message': str(config.get('message', 'tick'))},
        )
    ]
