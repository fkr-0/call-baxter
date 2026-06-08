from pathlib import Path

from call_baxter.config import RuntimeFileConfig
from call_baxter.runtime import build_runtime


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
