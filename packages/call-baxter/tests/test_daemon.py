from pathlib import Path

from fastapi.testclient import TestClient

from call_baxter.daemon.app import create_app


def test_daemon_exposes_health_and_ingress(tmp_path: Path) -> None:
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
    app = create_app(str(config_path), str(tmp_path / 'state.db'))
    client = TestClient(app)

    health = client.get('/v1/health')
    assert health.status_code == 200
    assert health.json()['ok'] is True

    ingress = client.post(
        '/v1/ingress/telegram.update',
        json={
            'payload': {
                'update_id': 1,
                'message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'text': 'hello',
                    'chat': {'id': 123, 'type': 'private'},
                    'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
                }
            }
        },
    )
    assert ingress.status_code == 200
    assert ingress.json()['emitted_refs']


def test_webhook_and_poll_alias_routes(tmp_path: Path) -> None:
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
    app = create_app(str(config_path), str(tmp_path / 'cb.db'))
    client = TestClient(app)

    resp = client.post(
        '/v1/webhooks/telegram.update',
        json={
            'payload': {
                'update_id': 1,
                'message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'text': 'hello',
                    'chat': {'id': 123, 'type': 'private'},
                    'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
                }
            }
        },
    )
    assert resp.status_code == 200
    resp2 = client.post('/v1/poll/system.heartbeat', json={'config': {'message': 'poll'}})
    assert resp2.status_code == 200


def test_daemon_serves_read_only_console_dashboard(tmp_path: Path) -> None:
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
    app = create_app(str(config_path), str(tmp_path / 'cb.db'))
    client = TestClient(app)

    response = client.get('/ui')

    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/html')
    html = response.text
    assert 'Baxter Console' in html
    for section in ['Health', 'Plugins', 'Rules', 'Events', 'Actions', 'Pollers', 'Schedules']:
        assert section in html
    assert 'call_baxter.plugins.system' in html
    assert 'system.heartbeat' in html
