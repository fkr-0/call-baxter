from pathlib import Path

from fastapi.testclient import TestClient

from tg_agent_cli.daemon.app import create_app


def test_daemon_ingest_and_list_messages(tmp_path: Path) -> None:
    app = create_app(database_url=str(tmp_path / 'state.db'))
    client = TestClient(app)

    response = client.post(
        '/v1/updates/ingest',
        json={
            'bot_ref': 'bot:main',
            'source': 'inject',
            'update': {
                'update_id': 443201,
                'message': {
                    'message_id': 9811,
                    'date': 1710000000,
                    'text': 'hello there',
                    'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                    'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
                },
            },
        },
    )
    assert response.status_code == 200

    listed = client.get('/v1/messages', params={'chat_ref': 'chat:-1001234567890'})
    assert listed.status_code == 200
    payload = listed.json()
    assert payload['items'][0]['ref'] == 'msg:-1001234567890/9811'
