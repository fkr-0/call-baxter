from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from call_baxter.config import RetentionSpec, RuntimeFileConfig
from call_baxter.runtime import build_runtime
from call_baxter.store.db import Database


def _iso(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def test_database_prunes_events_and_actions_older_than_configured_retention(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    old_event = db.record_event('system', 'system.old', None, _iso(30), {}, None, None)
    new_event = db.record_event('system', 'system.new', None, _iso(1), {}, None, None)
    old_action = db.record_action('system.old', None, {})
    new_action = db.record_action('system.new', None, {})
    db.execute('UPDATE events SET received_at = ? WHERE ref = ?', (_iso(30), old_event))
    db.execute('UPDATE events SET received_at = ? WHERE ref = ?', (_iso(1), new_event))
    db.execute('UPDATE actions SET created_at = ? WHERE ref = ?', (_iso(30), old_action))
    db.execute('UPDATE actions SET created_at = ? WHERE ref = ?', (_iso(1), new_action))

    result = db.prune_history(now_iso=datetime.now(timezone.utc).isoformat(), event_retention_days=7, action_retention_days=7)

    assert result == {'events_deleted': 1, 'actions_deleted': 1}
    assert [event['ref'] for event in db.list_events()] == [new_event]
    assert [action['ref'] for action in db.list_actions()] == [new_action]


def test_runtime_due_schedule_cycle_runs_configured_retention_cleanup(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    cfg = RuntimeFileConfig(
        rules_dir=str(rules_dir),
        retention=RetentionSpec(enabled=True, events_days=7, actions_days=7, cleanup_interval_seconds=3600),
    )
    runtime = build_runtime(cfg, tmp_path / 'state.db')
    old_event = runtime.db.record_event('system', 'system.old', None, _iso(30), {}, None, None)
    runtime.db.execute('UPDATE events SET received_at = ? WHERE ref = ?', (_iso(30), old_event))

    runtime.run_due_schedules()

    assert runtime.db.list_events() == []
    assert runtime.db.get_plugin_state('system.retention', 'last_cleanup_at') is not None
