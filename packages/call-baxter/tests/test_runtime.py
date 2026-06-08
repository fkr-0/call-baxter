from pathlib import Path

from call_baxter.config import RuntimeFileConfig
from call_baxter.runtime import build_runtime


def test_telegram_ingress_publishes_normalized_events(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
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
    stored = runtime.list_events(kind='telegram.message.new')
    assert stored[0]['kind'] == 'telegram.message.new'
    assert stored[0]['attrs']['text'] == 'hello'
