from pathlib import Path

from fastapi.testclient import TestClient

from tg_agent_cli.daemon.app import create_app


def test_daemon_lists_callbacks_media_and_poll_schedules(tmp_path: Path) -> None:
    app = create_app(database_url=str(tmp_path / 'state.db'))
    client = TestClient(app)

    ingest = client.post(
        '/v1/updates/ingest',
        json={
            'bot_ref': 'bot:main',
            'source': 'inject',
            'update': {
                'update_id': 5001,
                'callback_query': {
                    'id': 'cbq-1',
                    'chat_instance': 'ci-1',
                    'data': 'approve',
                    'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
                    'message': {
                        'message_id': 88,
                        'date': 1710000000,
                        'caption': 'diagram',
                        'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                        'from': {'id': 7, 'is_bot': True, 'first_name': 'Bot', 'username': 'opsbot'},
                        'document': {
                            'file_id': 'doc-1',
                            'file_unique_id': 'uniq-doc-1',
                            'file_name': 'diagram.pdf',
                            'mime_type': 'application/pdf',
                            'file_size': 128,
                        },
                    },
                },
            },
        },
    )
    assert ingest.status_code == 200

    callbacks = client.get('/v1/callbacks')
    assert callbacks.status_code == 200
    assert callbacks.json()['items'][0]['ref'] == 'cbq:cbq-1'

    media = client.get('/v1/media', params={'message_ref': 'msg:-1001234567890/88'})
    assert media.status_code == 200
    assert media.json()['items'][0]['media_kind'] == 'document'

    added = client.post(
        '/v1/poll/schedules',
        json={'name': 'default', 'interval_seconds': 60, 'allowed_updates': ['message', 'callback_query']},
    )
    assert added.status_code == 200
    assert added.json()['name'] == 'default'

    listed = client.get('/v1/poll/schedules')
    assert listed.status_code == 200
    assert listed.json()['items'][0]['name'] == 'default'
