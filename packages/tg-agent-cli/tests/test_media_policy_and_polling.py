from pathlib import Path

from tg_agent_cli.cli.app import run_cli
from tg_agent_cli.ingest.normalize import MediaPolicy, ingest_update
from tg_agent_cli.services.media import MediaQueryService
from tg_agent_cli.services.polling import HookRegistry, PollingService
from tg_agent_cli.store.db import Database


class FakeTelegramApi:
    def __init__(self) -> None:
        self.file_requests: list[str] = []
        self.download_requests: list[str] = []
        self.updates_calls: list[dict[str, object]] = []

    def get_updates(
        self,
        *,
        offset: int | None = None,
        limit: int = 100,
        timeout: int = 0,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, object]]:
        self.updates_calls.append(
            {
                'offset': offset,
                'limit': limit,
                'timeout': timeout,
                'allowed_updates': allowed_updates,
            }
        )
        return [
            {
                'update_id': 6001,
                'message': {
                    'message_id': 77,
                    'date': 1710000000,
                    'caption': 'diagram',
                    'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                    'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
                    'document': {
                        'file_id': 'doc-1',
                        'file_unique_id': 'uniq-doc-1',
                        'file_name': 'diagram.pdf',
                        'mime_type': 'application/pdf',
                        'file_size': 128,
                    },
                },
            }
        ]

    def get_file(self, file_id: str) -> dict[str, object]:
        self.file_requests.append(file_id)
        return {'file_id': file_id, 'file_unique_id': f'uniq-{file_id}', 'file_path': f'documents/{file_id}.bin'}

    def download_file_bytes(self, file_path: str) -> bytes:
        self.download_requests.append(file_path)
        return b'pdf-bytes'



def test_ingest_downloads_media_to_directory_when_policy_requests_files(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    api = FakeTelegramApi()

    update_ref = ingest_update(
        db,
        bot_ref='bot:main',
        source='inject',
        update={
            'update_id': 443201,
            'message': {
                'message_id': 9811,
                'date': 1710000000,
                'caption': 'diagram',
                'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
                'document': {
                    'file_id': 'doc-1',
                    'file_unique_id': 'uniq-doc-1',
                    'file_name': 'diagram.pdf',
                    'mime_type': 'application/pdf',
                    'file_size': 128,
                },
            },
        },
        api=api,
        media_policy=MediaPolicy(storage_mode='file', base_dir=tmp_path / 'media-store'),
    )

    assert update_ref == 'upd:443201'

    items = MediaQueryService(db).list_media(message_ref='msg:-1001234567890/9811')
    assert len(items) == 1
    item = items[0]
    assert item.storage_mode == 'file'
    assert item.download_status == 'downloaded'
    assert item.local_path is not None
    assert Path(item.local_path).read_bytes() == b'pdf-bytes'
    assert api.file_requests == ['doc-1']
    assert api.download_requests == ['documents/doc-1.bin']



def test_polling_service_runs_due_schedule_and_notifies_registered_hook(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    api = FakeTelegramApi()
    seen: list[tuple[str, list[str]]] = []

    registry = HookRegistry()
    registry.register('capture', lambda event: seen.append((event.schedule_name, event.update_refs)))

    service = PollingService(db, api, hook_registry=registry)
    service.create_schedule(name='default', interval_seconds=30, allowed_updates=['message'], hook_names=['capture'])

    runs = service.run_due_schedules()

    assert len(runs) == 1
    assert runs[0].processed_count == 1
    assert runs[0].update_refs == ['upd:6001']
    assert seen == [('default', ['upd:6001'])]
    assert api.updates_calls[0]['allowed_updates'] == ['message']



def test_cli_exposes_media_and_poll_schedule_commands(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    ingest_update(
        db,
        bot_ref='bot:main',
        source='inject',
        update={
            'update_id': 443201,
            'callback_query': {
                'id': 'abc123',
                'chat_instance': 'ci-1',
                'data': 'approve',
                'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
                'message': {
                    'message_id': 9811,
                    'date': 1710000000,
                    'text': 'approve?',
                    'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                    'from': {'id': 7, 'is_bot': True, 'first_name': 'Bot', 'username': 'opsbot'},
                },
            },
        },
    )

    callback_output = run_cli([
        '--database-url',
        str(tmp_path / 'state.db'),
        'callbacks',
        'list',
    ])
    assert 'cbq:abc123' in callback_output

    poll_output = run_cli([
        '--database-url',
        str(tmp_path / 'state.db'),
        'poll',
        'schedules',
        'add',
        '--name',
        'default',
        '--interval-seconds',
        '60',
        '--allowed-updates',
        'message,callback_query',
    ])
    assert 'default' in poll_output
    assert '60' in poll_output
