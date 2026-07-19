from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from call_baxter.context import ContextSpec
from call_baxter.models import ActionDefinition, ActionInvocation, ActionResult, EventEnvelope
from call_baxter.registry import Registry
from call_baxter.runtime_actions import ActionRunner
from call_baxter.store.db import Database


def test_executor_exception_is_persisted_and_runs_error_chain(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    registry = Registry()

    def fail(action: ActionInvocation, runtime: object) -> ActionResult:
        raise RuntimeError('upstream unavailable')

    def recover(action: ActionInvocation, runtime: object) -> ActionResult:
        return ActionResult(ok=True, code='recovered', outputs={'reason': action.args['reason']})

    registry.add_action_type(
        ActionDefinition(kind='test.fail', description='Fail', expects=ContextSpec()),
        executor=fail,
    )
    registry.add_action_type(
        ActionDefinition(kind='test.recover', description='Recover', expects=ContextSpec()),
        executor=recover,
    )
    runner = ActionRunner(db=db, runtime_context=object())
    event = EventEnvelope(
        source='test',
        kind='test.event',
        subject_ref='subject:1',
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    refs, ok = runner.run_chain(
        ActionInvocation(
            kind='test.fail',
            on_error=[
                ActionInvocation(kind='test.recover', args={'reason': '{{ result.message }}'})
            ],
        ),
        event,
        registry,
    )

    assert ok is False
    assert len(refs) == 2
    actions = db.list_actions()
    assert [item['status'] for item in actions] == ['error', 'ok']
    assert actions[0]['result']['code'] == 'executor-error'
    assert actions[0]['error'] == 'RuntimeError: upstream unavailable'
    assert actions[1]['args']['reason'] == 'RuntimeError: upstream unavailable'


def test_failed_success_follow_up_marks_the_whole_chain_failed(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    registry = Registry()

    registry.add_action_type(
        ActionDefinition(kind='test.ok', description='OK', expects=ContextSpec()),
        executor=lambda _action, _runtime: ActionResult(ok=True, code='ok'),
    )
    registry.add_action_type(
        ActionDefinition(kind='test.fail', description='Fail', expects=ContextSpec()),
        executor=lambda _action, _runtime: ActionResult(ok=False, code='failed'),
    )
    runner = ActionRunner(db=db, runtime_context=object())
    event = EventEnvelope(
        source='test',
        kind='test.event',
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    refs, ok = runner.run_chain(
        ActionInvocation(
            kind='test.ok',
            on_success=[ActionInvocation(kind='test.fail')],
        ),
        event,
        registry,
    )

    assert ok is False
    assert len(refs) == 2
    assert [item['status'] for item in db.list_actions()] == ['ok', 'error']


def test_nested_follow_up_uses_its_immediate_parent_result(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    registry = Registry()

    def emit(action: ActionInvocation, _runtime: object) -> ActionResult:
        return ActionResult(ok=True, outputs={'value': action.args.get('value', 'root')})

    registry.add_action_type(
        ActionDefinition(kind='test.emit', description='Emit', expects=ContextSpec()),
        executor=emit,
    )
    runner = ActionRunner(db=db, runtime_context=object())
    event = EventEnvelope(
        source='test',
        kind='test.event',
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    refs, ok = runner.run_chain(
        ActionInvocation(
            kind='test.emit',
            args={'value': 'first'},
            on_success=[
                ActionInvocation(
                    kind='test.emit',
                    args={'value': '{{ result.outputs.value }}-second'},
                    on_success=[
                        ActionInvocation(
                            kind='test.emit',
                            args={'value': '{{ result.outputs.value }}-third'},
                        )
                    ],
                )
            ],
        ),
        event,
        registry,
    )

    assert ok is True
    assert len(refs) == 3
    assert [item['args']['value'] for item in db.list_actions()] == [
        'first',
        'first-second',
        'first-second-third',
    ]
