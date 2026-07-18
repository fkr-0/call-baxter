from pathlib import Path

from fastapi.testclient import TestClient

from tg_agent_cli.daemon.app import create_app
import tg_agent_cli.daemon.app as daemon_app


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
        headers={'Authorization': 'bearer expected-token'},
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


def test_daemon_rejects_invalid_poll_schedule_bounds(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv('CALL_BAXTER_INGRESS_TOKEN', raising=False)
    client = TestClient(create_app(database_url=str(tmp_path / 'state.db')))

    zero_interval = client.post(
        '/v1/poll/schedules',
        json={'name': 'bad', 'interval_seconds': 0},
    )
    excessive_limit = client.post(
        '/v1/poll/once',
        json={'limit': 101},
    )

    assert zero_interval.status_code == 422
    assert excessive_limit.status_code == 422


def test_live_status_requires_configured_bot_token(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv('CALL_BAXTER_INGRESS_TOKEN', raising=False)
    client = TestClient(create_app(database_url=str(tmp_path / 'state.db')))

    response = client.get('/v1/status?live=true')

    assert response.status_code == 400
    assert response.json()['detail'] == 'bot_token is required for live Telegram API commands'


def test_daemon_rejects_unbounded_list_limits(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv('CALL_BAXTER_INGRESS_TOKEN', raising=False)
    client = TestClient(create_app(database_url=str(tmp_path / 'state.db')))

    assert client.get('/v1/messages?limit=0').status_code == 422
    assert client.get('/v1/updates?limit=1001').status_code == 422
    assert client.get('/v1/poll/runs?limit=-1').status_code == 422


def test_daemon_reuses_and_closes_telegram_api_client(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv('CALL_BAXTER_INGRESS_TOKEN', raising=False)

    class FakeApi:
        def __init__(self, bot_token: str, api_base: str) -> None:
            self.bot_token = bot_token
            self.api_base = api_base
            self.closed = False
            instances.append(self)

        def close(self) -> None:
            self.closed = True

    instances: list[FakeApi] = []
    monkeypatch.setattr(daemon_app, 'TelegramBotApi', FakeApi)

    with TestClient(
        create_app(database_url=str(tmp_path / 'state.db'), bot_token='123:test')
    ) as client:
        assert client.get('/v1/status').status_code == 200
        assert client.get('/v1/poll/schedules').status_code == 200
        assert client.get('/v1/status').status_code == 200
        assert len(instances) == 1
        assert instances[0].closed is False

    assert instances[0].closed is True
