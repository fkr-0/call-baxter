from pathlib import Path

from fastapi.testclient import TestClient

from call_baxter.config import RuntimeFileConfig
from call_baxter.daemon.app import _uvicorn_kwargs, create_app


def test_runtime_file_config_expands_env_variables(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv('TGCLI_BOT_TOKEN', '123:abc')
    monkeypatch.setenv('TG_MEDIA_DIR', str(tmp_path / 'media'))
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - module: call_baxter.plugins.telegram',
                '    config:',
                '      bot_token: ${TGCLI_BOT_TOKEN}',
                '      projection_media_base_dir: ${TG_MEDIA_DIR}',
                f'rules_dir: {rules_dir}',
            ]
        ),
        encoding='utf-8',
    )

    cfg = RuntimeFileConfig.load(config_path)

    plugin = cfg.normalized_plugins()[0]
    assert plugin.config['bot_token'] == '123:abc'
    assert plugin.config['projection_media_base_dir'] == str(tmp_path / 'media')


def test_webhook_route_accepts_raw_payload_without_wrapper(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.telegram',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'state.db'))
    client = TestClient(app)

    resp = client.post(
        '/v1/webhooks/telegram.update',
        json={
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

    assert resp.status_code == 200
    assert resp.json()['ingress_name'] == 'telegram.update'
    assert resp.json()['emitted_refs']


def test_uvicorn_kwargs_prefer_unix_socket() -> None:
    kwargs = _uvicorn_kwargs(host='127.0.0.1', port=8943, uds='/srv/run/cb.sock')

    assert kwargs == {'uds': '/srv/run/cb.sock'}


def test_http_runtime_client_uses_unix_socket_transport() -> None:
    from call_baxter.client import HttpRuntimeClient

    client = HttpRuntimeClient('http+unix:///srv/run/cb.sock')

    assert client.base_url == 'http://call-baxter'
    assert client.transport_socket_path == '/srv/run/cb.sock'
