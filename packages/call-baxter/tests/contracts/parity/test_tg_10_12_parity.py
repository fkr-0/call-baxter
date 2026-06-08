from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from call_baxter.config import RuntimeFileConfig
from call_baxter.daemon.app import create_app
from call_baxter.models import EventEnvelope
from call_baxter.runtime import build_runtime
from tests.contracts.fixtures.projection_assertions import projection_counts
from tests.contracts.fixtures.telegram_updates import callback_update, media_update


def test_tg_10_reload_safety_rules_update_and_runtime_remains_usable(tmp_path):
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    rule_file = rules_dir / '01-r.yml'
    rule_file.write_text(
        '\n'.join(
            [
                'id: first',
                'enabled: true',
                'match:',
                '  source: system',
                '  kind: system.heartbeat',
                'actions:',
                '  - kind: log.write',
                '    args:',
                '      message: first',
            ]
        ),
        encoding='utf-8',
    )
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(['plugins:', '  - call_baxter.plugins.system', f'rules_dir: {rules_dir}', 'schedules: []']),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')
    first = runtime.reload()
    assert first['rules']['count'] == 1

    rule_file.write_text(
        '\n'.join(
            [
                'id: second',
                'enabled: true',
                'match:',
                '  source: system',
                '  kind: system.heartbeat',
                'actions:',
                '  - kind: log.write',
                '    args:',
                '      message: second',
            ]
        ),
        encoding='utf-8',
    )
    second = runtime.reload()
    assert second['rules']['ids'] == ['second']

    rule_file.write_text('id: broken\nmatch: [', encoding='utf-8')
    with pytest.raises(Exception):
        runtime.reload()

    runtime.publish_event(
        EventEnvelope(
            source='system',
            kind='system.heartbeat',
            occurred_at=datetime.now(timezone.utc),
            attrs={'message': 'tick'},
        )
    )
    actions = runtime.list_actions(kind='log.write')
    assert actions
    assert actions[-1]['args']['message'] == 'second'


def test_tg_11_projection_compatibility_callback_and_media(tmp_path):
    tg_db = tmp_path / 'tg.db'
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - module: call_baxter.plugins.telegram',
                '    config:',
                '      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi',
                f'      projection_database_url: "{tg_db}"',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / 'cb.db')

    runtime.run_ingress('telegram.update', callback_update(update_id=2001))
    runtime.run_ingress('telegram.update', media_update(update_id=2002))
    counts = projection_counts(tg_db)
    assert counts['messages'] >= 2
    assert counts['callbacks'] == 1
    assert counts['media'] >= 1


def test_tg_12_security_contract_ingress_requires_auth(tmp_path, monkeypatch):
    config_path = tmp_path / 'config.yml'
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    monkeypatch.setenv('CALL_BAXTER_INGRESS_TOKEN', 'topsecret')
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - module: call_baxter.plugins.telegram',
                '    config:',
                '      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'cb.db'))
    client = TestClient(app)
    payload = {'update_id': 1, 'message': {'message_id': 1, 'chat': {'id': 1, 'type': 'private'}}}

    missing = client.post('/v1/ingress/telegram.update', json=payload)
    assert missing.status_code == 401

    wrong = client.post(
        '/v1/ingress/telegram.update',
        json=payload,
        headers={'Authorization': 'Bearer wrong'},
    )
    assert wrong.status_code == 403

    ok = client.post(
        '/v1/ingress/telegram.update',
        json=payload,
        headers={'Authorization': 'Bearer topsecret'},
    )
    assert ok.status_code == 200
