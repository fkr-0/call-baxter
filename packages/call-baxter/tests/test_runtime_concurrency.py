from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest

from call_baxter.config import RuntimeFileConfig
from call_baxter.context import ContextSpec
from call_baxter.models import ActionDefinition, ActionInvocation, ActionResult, EventDefinition, EventEnvelope, MatchSpec, RuleSpec
from call_baxter.registry import Registry
from call_baxter.runtime import RuntimeApp, build_runtime
from call_baxter.store.db import Database


def _write_config(tmp_path: Path) -> Path:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    return config_path


def _event() -> EventEnvelope:
    return EventEnvelope(
        source='system',
        kind='system.heartbeat',
        occurred_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        attrs={'message': 'ok'},
    )


def _parallel_runtime(tmp_path: Path, executor: Callable[[ActionInvocation, RuntimeApp], ActionResult]) -> RuntimeApp:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    registry = Registry()
    registry.add_event_type(
        EventDefinition(kind='test.event', description='Test event', yields=ContextSpec())
    )
    registry.add_action_type(
        ActionDefinition(kind='test.action', description='Test action', expects=ContextSpec()),
        executor=executor,
    )
    rule = RuleSpec(
        id='parallel-rule',
        match=MatchSpec(kind='test.event'),
        execution_mode='parallel',
        actions=[
            ActionInvocation(kind='test.action', args={'idx': 1}),
            ActionInvocation(kind='test.action', args={'idx': 2}),
        ],
    )
    return RuntimeApp(config=RuntimeFileConfig(rules_dir=str(tmp_path)), db=db, registry=registry, rules=[rule])


def test_reload_failure_preserves_existing_registry_and_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = build_runtime(RuntimeFileConfig.load(_write_config(tmp_path)), tmp_path / 'state.db')
    original_plugins = runtime.list_plugins()
    original_rules = runtime.list_rules()

    def fail_plugin_load(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError('plugin load failed')

    monkeypatch.setattr('call_baxter.runtime_state.load_plugins', fail_plugin_load)

    with pytest.raises(RuntimeError, match='plugin load failed'):
        runtime.reload()

    assert runtime.list_plugins() == original_plugins
    assert runtime.list_rules() == original_rules
    assert runtime.publish_event(_event()).event_ref.startswith('evt:')


def test_runtime_state_revision_advances_only_for_committed_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = build_runtime(RuntimeFileConfig.load(_write_config(tmp_path)), tmp_path / 'state.db')
    registry_before, rules_before, revision_before = runtime.state.snapshot_with_revision()

    prepared = runtime.state.prepare_reload()
    _, _, revision_while_prepared = runtime.state.snapshot_with_revision()
    assert revision_while_prepared == revision_before

    runtime.state.commit_reload(prepared)
    registry_after, rules_after, revision_after = runtime.state.snapshot_with_revision()
    assert registry_after is not registry_before
    assert [rule.model_dump() for rule in rules_after] == [
        rule.model_dump() for rule in rules_before
    ]
    assert revision_after == revision_before + 1

    def fail_plugin_load(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError('plugin load failed')

    monkeypatch.setattr('call_baxter.runtime_state.load_plugins', fail_plugin_load)
    with pytest.raises(RuntimeError, match='plugin load failed'):
        runtime.reload()
    assert runtime.state.snapshot_with_revision()[2] == revision_after


def test_publish_during_blocked_reload_never_observes_empty_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = build_runtime(RuntimeFileConfig.load(_write_config(tmp_path)), tmp_path / 'state.db')
    reload_started = Event()
    allow_reload_to_finish = Event()
    publish_result: dict[str, Any] = {}

    def blocked_plugin_load(*args: Any, **kwargs: Any) -> None:
        reload_started.set()
        assert allow_reload_to_finish.wait(timeout=5)
        raise RuntimeError('reload intentionally blocked')

    monkeypatch.setattr('call_baxter.runtime_state.load_plugins', blocked_plugin_load)

    reload_thread = Thread(target=lambda: pytest.raises(RuntimeError, runtime.reload), daemon=True)
    reload_thread.start()
    assert reload_started.wait(timeout=5)

    def publish() -> None:
        try:
            publish_result['value'] = runtime.publish_event(_event())
        except Exception as exc:  # pragma: no cover - assertion below reports the exception
            publish_result['error'] = exc

    publish_thread = Thread(target=publish, daemon=True)
    publish_thread.start()
    publish_thread.join(timeout=0.2)
    allow_reload_to_finish.set()
    reload_thread.join(timeout=5)
    publish_thread.join(timeout=5)

    assert 'error' not in publish_result
    assert publish_result['value'].event_ref.startswith('evt:')


def test_parallel_rules_reuse_runtime_executor_across_publish_calls(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []

    def executor(action: ActionInvocation, runtime: RuntimeApp) -> ActionResult:
        calls.append(action.args)
        return ActionResult(ok=True, code='ok')

    runtime = _parallel_runtime(tmp_path, executor)
    event = EventEnvelope(
        source='test',
        kind='test.event',
        occurred_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        attrs={},
    )

    runtime.publish_event(event)
    first_executor = runtime.rules._executor
    runtime.publish_event(event)

    assert first_executor is not None
    assert runtime.rules._executor is first_executor
    assert len(calls) == 4

    first_executor.shutdown(wait=True)
    runtime.rules._executor = None


def test_parallel_rule_with_stop_on_error_runs_sequentially_and_stops(tmp_path: Path) -> None:
    calls: list[int] = []

    def executor(action: ActionInvocation, runtime: RuntimeApp) -> ActionResult:
        index = int(action.args['idx'])
        calls.append(index)
        return ActionResult(ok=index != 1, code='failed' if index == 1 else 'ok')

    runtime = _parallel_runtime(tmp_path, executor)
    _, rules = runtime.state.snapshot()
    rules[0].stop_on_error = True
    event = EventEnvelope(
        source='test',
        kind='test.event',
        occurred_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        attrs={},
    )

    runtime.publish_event(event)

    assert calls == [1]
    actions = runtime.list_actions()
    assert len(actions) == 1
    assert actions[0]['status'] == 'error'


def test_stop_on_error_honors_failed_success_follow_up(tmp_path: Path) -> None:
    calls: list[int] = []

    def executor(action: ActionInvocation, runtime: RuntimeApp) -> ActionResult:
        index = int(action.args['idx'])
        calls.append(index)
        return ActionResult(ok=index != 99, code='failed' if index == 99 else 'ok')

    runtime = _parallel_runtime(tmp_path, executor)
    _, rules = runtime.state.snapshot()
    rules[0].stop_on_error = True
    rules[0].actions[0].on_success = [
        ActionInvocation(kind='test.action', args={'idx': 99})
    ]
    event = EventEnvelope(
        source='test',
        kind='test.event',
        occurred_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        attrs={},
    )

    runtime.publish_event(event)

    assert calls == [1, 99]
    assert [item['status'] for item in runtime.list_actions()] == ['ok', 'error']


def test_parallel_rule_propagates_action_contract_errors(tmp_path: Path) -> None:
    calls: list[int] = []

    def executor(action: ActionInvocation, runtime: RuntimeApp) -> ActionResult:
        calls.append(int(action.args['idx']))
        return ActionResult(ok=True)

    runtime = _parallel_runtime(tmp_path, executor)
    _, rules = runtime.state.snapshot()
    rules[0].actions[0] = ActionInvocation(kind='missing.action')
    event = EventEnvelope(
        source='test',
        kind='test.event',
        occurred_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        attrs={},
    )

    with pytest.raises(KeyError, match='unknown action kind: missing.action'):
        runtime.publish_event(event)

    assert calls == [2]
    assert len(runtime.list_events()) == 1
    assert len(runtime.list_actions()) == 1


def test_database_initialization_enables_wal_and_busy_timeout(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()

    with db.connect() as conn:
        journal_mode = conn.execute('PRAGMA journal_mode').fetchone()[0]
        busy_timeout = conn.execute('PRAGMA busy_timeout').fetchone()[0]
        foreign_keys = conn.execute('PRAGMA foreign_keys').fetchone()[0]

    assert journal_mode.lower() == 'wal'
    assert busy_timeout >= 5000
    assert foreign_keys == 1


def test_concurrent_database_initialization_is_safe(tmp_path: Path) -> None:
    path = tmp_path / 'state.db'

    with ThreadPoolExecutor(max_workers=8) as pool:
        databases = list(pool.map(lambda _: Database(path), range(16)))
        list(pool.map(lambda database: database.init_schema(), databases))

    assert databases[0].table_count('events') == 0
    with databases[0].connect() as conn:
        assert conn.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal'


def test_event_reference_assignment_rolls_back_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()

    def fail_ref(row_id: int) -> str:
        raise RuntimeError('reference generation failed')

    monkeypatch.setattr('call_baxter.store.db.make_event_ref', fail_ref)

    with pytest.raises(RuntimeError, match='reference generation failed'):
        db.record_event(
            source='test',
            kind='test.event',
            subject_ref=None,
            occurred_at='2026-01-01T00:00:00+00:00',
            attrs={},
            raw_ref=None,
            trace_id=None,
        )

    assert db.table_count('events') == 0


def test_action_reference_assignment_rolls_back_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()

    def fail_ref(row_id: int) -> str:
        raise RuntimeError('reference generation failed')

    monkeypatch.setattr('call_baxter.store.db.make_action_ref', fail_ref)

    with pytest.raises(RuntimeError, match='reference generation failed'):
        db.record_action('test.action', None, {})

    assert db.table_count('actions') == 0
