from pathlib import Path

from fastapi.testclient import TestClient

from tg_agent_cli.daemon.app import create_app


def test_daemon_rejects_v1_requests_without_configured_bearer_token(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv('CALL_BAXTER_INGRESS_TOKEN', 'expected-token')
    client = TestClient(create_app(database_url=str(tmp_path / 'state.db')))

    missing = client.post(
        '/v1/actions/send-text',
        json={'chat_ref': 'chat:1', 'text': 'hello'},
    )
    wrong = client.post(
        '/v1/actions/send-text',
        json={'chat_ref': 'chat:1', 'text': 'hello'},
        headers={'Authorization': 'Bearer wrong-token'},
    )
    valid = client.post(
        '/v1/actions/send-text',
        json={'chat_ref': 'chat:1', 'text': 'hello'},
        headers={'Authorization': 'Bearer expected-token'},
    )

    assert missing.status_code == 401
    assert missing.json()['detail'] == 'Missing bearer token'
    assert wrong.status_code == 403
    assert wrong.json()['detail'] == 'Invalid token'
    assert valid.status_code == 400
    assert valid.json()['detail'] == 'bot_token is required for live Telegram API commands'


def test_daemon_accepts_unauthenticated_v1_requests_when_token_is_unset(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv('CALL_BAXTER_INGRESS_TOKEN', raising=False)
    client = TestClient(create_app(database_url=str(tmp_path / 'state.db')))

    response = client.get('/v1/messages')

    assert response.status_code == 200


def test_daemon_healthz_does_not_require_bearer_token(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv('CALL_BAXTER_INGRESS_TOKEN', 'expected-token')
    client = TestClient(create_app(database_url=str(tmp_path / 'state.db')))

    response = client.get('/healthz')

    assert response.status_code == 200
    assert response.json() == {'status': 'ok'}
