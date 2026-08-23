from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from call_baxter.config import RetentionSpec, RuntimeFileConfig
from call_baxter.runtime import build_runtime
from call_baxter.runtime_policy import PolicyReadService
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


def test_orphaned_follow_up_after_action_retention_is_not_replay_eligible(
    tmp_path: Path,
) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / 'retention-chain.yml').write_text(
        '''
id: retention-chain
match:
  source: system
  kind: system.heartbeat
actions:
  - kind: log.write
    args:
      message: root
    on_success:
      - kind: log.write
        args:
          message: retained-follow-up
'''.strip()
        + '\n',
        encoding='utf-8',
    )
    runtime = build_runtime(
        RuntimeFileConfig(
            plugins=['call_baxter.plugins.system'],
            rules_dir=str(rules_dir),
        ),
        tmp_path / 'retention-chain.db',
    )
    published = runtime.run_poller('system.heartbeat', {'message': 'tick'})
    event_ref = published.emitted_refs[0]
    actions = runtime.db.list_actions(event_ref=event_ref)
    root_ref, follow_ref = [item['ref'] for item in actions]
    runtime.db.execute('UPDATE actions SET created_at = ? WHERE ref = ?', (_iso(30), root_ref))
    runtime.db.execute('UPDATE actions SET created_at = ? WHERE ref = ?', (_iso(1), follow_ref))

    runtime.db.prune_history(
        now_iso=datetime.now(timezone.utc).isoformat(),
        event_retention_days=None,
        action_retention_days=7,
    )

    retained = runtime.db.list_actions(event_ref=event_ref)
    assert [item['ref'] for item in retained] == [follow_ref]
    assert retained[0]['action_chain_ref'] is None
    assert runtime.db.action_evidence_fingerprint_status(follow_ref) == 'mismatch'
    result = PolicyReadService(
        runtime.db,
        runtime.state,
        runtime.rules,
    ).action_replay_eligibility(event_ref, limit=10)
    assert result.eligible_chain_count == 0
    assert 'action_chain_evidence_mismatch' in result.chains[0].blockers
