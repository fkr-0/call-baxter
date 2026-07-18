from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
import time

import pytest

from call_baxter.config import RuntimeFileConfig
from call_baxter.models import PollerRunResult, ScheduleSpec
from call_baxter.runtime import build_runtime
from call_baxter.runtime_schedules import ScheduleManager
from call_baxter.store.db import Database


def test_publish_event_executes_rule_actions(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / 'hello.yml').write_text(
        '\n'.join(
            [
                'id: hello-log',
                'enabled: true',
                'match:',
                '  source: telegram',
                '  kind: telegram.message.new',
                '  attrs:',
                '    text: hello',
                'actions:',
                '  - kind: log.write',
                '    args:',
                '      message: "saw {{ event.kind }}"',
            ]
        ),
        encoding='utf-8',
    )
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - call_baxter.plugins.telegram',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'state.db')

    result = runtime.run_ingress(
        'telegram.update',
        {
            'update_id': 1,
            'message': {
                'message_id': 99,
                'date': 1710000000,
                'text': 'hello',
                'chat': {'id': 123, 'type': 'private'},
                'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
            },
        },
    )

    assert result.emitted_refs
    actions = runtime.list_actions()
    assert actions
    assert actions[0]['kind'] == 'log.write'
    assert actions[0]['result']['message'] == 'saw telegram.message.new'


def test_run_due_schedules_executes_registered_poller(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                f'rules_dir: {rules_dir}',
                'schedules:',
                '  - name: heartbeat',
                '    poller: system.heartbeat',
                '    interval_seconds: 1',
                '    enabled: true',
                '    config:',
                '      message: scheduled',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'state.db')

    runs = runtime.run_due_schedules()

    assert runs
    assert runs[0]['poller'] == 'system.heartbeat'
    events = runtime.list_events(kind='system.heartbeat')
    assert events[0]['attrs']['message'] == 'scheduled'


def test_concurrent_schedule_ticks_execute_due_poller_once(tmp_path: Path) -> None:
    class SlowEvents:
        calls = 0

        def run_poller(self, name: str, config: dict[str, object]) -> PollerRunResult:
            type(self).calls += 1
            time.sleep(0.1)
            return PollerRunResult(poller_name=name, emitted_refs=['evt:1'])

    db = Database(tmp_path / 'state.db')
    db.init_schema()
    config = RuntimeFileConfig(
        schedules=[
            ScheduleSpec(
                name='heartbeat',
                poller='system.heartbeat',
                interval_seconds=1,
                config={'execution_lease_seconds': 30},
            )
        ]
    )
    manager = ScheduleManager(config=config, db=db, events=SlowEvents())  # type: ignore[arg-type]
    manager.sync_schedules()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: manager.run_due_schedules(), range(2)))

    assert SlowEvents.calls == 1
    assert sum(len(item) for item in results) == 1
    assert db.table_count('schedule_claims') == 0


def test_expired_schedule_claim_can_be_recovered(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    db.upsert_schedule('heartbeat', 'system.heartbeat', 1, True, {})

    first = db.try_claim_schedule(
        'heartbeat',
        now_iso='2026-01-01T00:00:00+00:00',
        lease_seconds=30,
    )
    blocked = db.try_claim_schedule(
        'heartbeat',
        now_iso='2026-01-01T00:00:10+00:00',
        lease_seconds=30,
    )
    recovered = db.try_claim_schedule(
        'heartbeat',
        now_iso='2026-01-01T00:00:31+00:00',
        lease_seconds=30,
    )

    assert first is not None
    assert blocked is None
    assert recovered is not None
    assert recovered != first
    assert db.finish_schedule_run('heartbeat', first) is False
    assert db.finish_schedule_run(
        'heartbeat',
        recovered,
        ran_at='2026-01-01T00:00:32+00:00',
    ) is True


def test_schedule_claim_can_be_renewed_but_not_revived_after_expiry(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    db.upsert_schedule('heartbeat', 'system.heartbeat', 1, True, {})
    token = db.try_claim_schedule(
        'heartbeat',
        now_iso='2026-01-01T00:00:00+00:00',
        lease_seconds=10,
    )
    assert token is not None

    assert db.renew_schedule_claim(
        'heartbeat',
        token,
        now_iso='2026-01-01T00:00:05+00:00',
        lease_seconds=10,
    ) is True
    assert db.try_claim_schedule(
        'heartbeat',
        now_iso='2026-01-01T00:00:11+00:00',
        lease_seconds=10,
    ) is None
    assert db.renew_schedule_claim(
        'heartbeat',
        token,
        now_iso='2026-01-01T00:00:16+00:00',
        lease_seconds=10,
    ) is False
    assert db.finish_schedule_run(
        'heartbeat',
        token,
        ran_at='2026-01-01T00:00:16+00:00',
    ) is False


def test_schedule_heartbeat_prevents_reclaim_during_long_poller(tmp_path: Path) -> None:
    started = Event()
    release = Event()

    class BlockingEvents:
        calls = 0

        def run_poller(self, name: str, config: dict[str, object]) -> PollerRunResult:
            type(self).calls += 1
            started.set()
            assert release.wait(timeout=3)
            return PollerRunResult(poller_name=name, emitted_refs=['evt:1'])

    db = Database(tmp_path / 'state.db')
    db.init_schema()
    config = RuntimeFileConfig(
        schedules=[
            ScheduleSpec(
                name='heartbeat',
                poller='system.heartbeat',
                interval_seconds=1,
                config={
                    'execution_lease_seconds': 1,
                    'execution_heartbeat_seconds': 0.1,
                },
            )
        ]
    )
    manager = ScheduleManager(config=config, db=db, events=BlockingEvents())  # type: ignore[arg-type]
    manager.sync_schedules()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(manager.run_due_schedules)
        assert started.wait(timeout=1)
        time.sleep(1.15)
        second = manager.run_due_schedules()
        release.set()
        first_result = first.result(timeout=2)

    assert second == []
    assert first_result[0]['emitted_refs'] == ['evt:1']
    assert BlockingEvents.calls == 1
    assert db.table_count('schedule_claims') == 0


def test_worker_that_loses_schedule_lease_does_not_mutate_shared_backoff(
    tmp_path: Path,
    monkeypatch,
) -> None:
    class SuccessfulEvents:
        def run_poller(self, name: str, config: dict[str, object]) -> PollerRunResult:
            return PollerRunResult(poller_name=name, emitted_refs=['evt:1'])

    db = Database(tmp_path / 'state.db')
    db.init_schema()
    config = RuntimeFileConfig(
        schedules=[
            ScheduleSpec(
                name='heartbeat',
                poller='system.heartbeat',
                interval_seconds=1,
            )
        ]
    )
    manager = ScheduleManager(config=config, db=db, events=SuccessfulEvents())  # type: ignore[arg-type]
    manager.sync_schedules()
    sentinel = {'owner': 'newer-worker'}
    db.set_plugin_state('system.schedule_backoff', 'heartbeat', sentinel)
    monkeypatch.setattr(db, 'finish_schedule_run', lambda *args, **kwargs: False)

    result = manager.run_due_schedules()

    assert result[0]['error'] == 'schedule execution lease lost before completion'
    assert db.get_plugin_state('system.schedule_backoff', 'heartbeat') == sentinel


def test_reload_rereads_config_and_disables_removed_schedule(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                f'rules_dir: {rules_dir}',
                'schedules:',
                '  - name: heartbeat',
                '    poller: system.heartbeat',
                '    interval_seconds: 60',
                '    enabled: true',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path),
        database_url=tmp_path / 'state.db',
    )
    assert runtime.config.config_path == str(config_path.resolve())
    assert runtime.db.list_schedules()[0]['enabled'] is True

    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                f'rules_dir: {rules_dir}',
                'schedules: []',
                'retention:',
                '  enabled: true',
                '  events_days: 7',
            ]
        ),
        encoding='utf-8',
    )

    result = runtime.reload()

    assert result['config_path'] == str(config_path.resolve())
    assert runtime.config.retention.enabled is True
    assert runtime.config.retention.events_days == 7
    assert runtime.config.schedules == []
    persisted = runtime.db.list_schedules()
    assert len(persisted) == 1
    assert persisted[0]['name'] == 'heartbeat'
    assert persisted[0]['enabled'] is False
    assert runtime.run_due_schedules() == []


def test_reload_does_not_publish_new_runtime_if_schedule_sync_fails(
    tmp_path: Path, monkeypatch
) -> None:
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
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path),
        database_url=tmp_path / 'state.db',
    )
    original_config = runtime.config
    original_plugins = runtime.list_plugins()

    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - call_baxter.plugins.telegram',
                f'rules_dir: {rules_dir}',
                'schedules:',
                '  - name: heartbeat',
                '    poller: system.heartbeat',
                '    interval_seconds: 60',
            ]
        ),
        encoding='utf-8',
    )

    def fail_sync(config: RuntimeFileConfig) -> list[dict[str, object]]:
        raise RuntimeError('schedule transaction failed')

    monkeypatch.setattr(runtime.schedules, 'sync_config', fail_sync)

    with pytest.raises(RuntimeError, match='schedule transaction failed'):
        runtime.reload()

    assert runtime.config is original_config
    assert runtime.state.config is original_config
    assert runtime.list_plugins() == original_plugins
    assert runtime.db.list_schedules() == []


def test_reload_rejects_invalid_rules_without_dropping_active_state(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    active_rule = rules_dir / 'active.yml'
    active_rule.write_text(
        '\n'.join(
            [
                'id: active',
                'match:',
                '  kind: system.heartbeat',
                'actions: []',
            ]
        ),
        encoding='utf-8',
    )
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
    runtime = build_runtime(
        RuntimeFileConfig.load(config_path),
        database_url=tmp_path / 'state.db',
    )
    original_rules = runtime.list_rules()
    active_rule.write_text('id: [unterminated\n', encoding='utf-8')

    with pytest.raises(ValueError, match='invalid rule set'):
        runtime.reload()

    assert runtime.list_rules() == original_rules
