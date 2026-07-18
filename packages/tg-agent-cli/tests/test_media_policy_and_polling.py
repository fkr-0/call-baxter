from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time

import pytest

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


def test_ingest_sanitizes_user_controlled_media_filename(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    api = FakeTelegramApi()
    media_root = tmp_path / 'media-store'

    ingest_update(
        db,
        bot_ref='bot:main',
        source='inject',
        update={
            'update_id': 443202,
            'message': {
                'message_id': 9812,
                'date': 1710000000,
                'caption': 'unsafe filename',
                'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice'},
                'document': {
                    'file_id': 'doc-1',
                    'file_unique_id': 'uniq-doc-1',
                    'file_name': '../../../../outside.pdf',
                    'mime_type': 'application/pdf',
                },
            },
        },
        api=api,
        media_policy=MediaPolicy(storage_mode='file', base_dir=media_root),
    )

    item = MediaQueryService(db).list_media(message_ref='msg:-1001234567890/9812')[0]
    assert item.local_path is not None
    local_path = Path(item.local_path).resolve()
    assert local_path.is_relative_to(media_root.resolve())
    assert local_path.name == '00-outside.pdf'
    assert local_path.read_bytes() == b'pdf-bytes'


def test_message_edit_replaces_and_removes_obsolete_local_media(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    api = FakeTelegramApi()
    media_root = tmp_path / 'media-store'

    def update(update_id: int, edit_date: int | None, file_id: str) -> dict[str, object]:
        message: dict[str, object] = {
            'message_id': 9813,
            'date': 1710000000,
            'caption': file_id,
            'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
            'document': {
                'file_id': file_id,
                'file_unique_id': f'unique-{file_id}',
                'file_name': f'{file_id}.pdf',
                'mime_type': 'application/pdf',
            },
        }
        if edit_date is not None:
            message['edit_date'] = edit_date
            return {'update_id': update_id, 'edited_message': message}
        return {'update_id': update_id, 'message': message}

    ingest_update(
        db,
        bot_ref='bot:main',
        source='inject',
        update=update(443203, None, 'old-doc'),
        api=api,
        media_policy=MediaPolicy(storage_mode='file', base_dir=media_root),
    )
    old_path = Path(
        MediaQueryService(db).list_media(message_ref='msg:-1001234567890/9813')[0].local_path
        or ''
    )
    assert old_path.exists()

    ingest_update(
        db,
        bot_ref='bot:main',
        source='inject',
        update=update(443204, 1710000100, 'new-doc'),
        api=api,
        media_policy=MediaPolicy(storage_mode='file', base_dir=media_root),
    )
    new_path = Path(
        MediaQueryService(db).list_media(message_ref='msg:-1001234567890/9813')[0].local_path
        or ''
    )

    assert new_path.exists()
    assert new_path != old_path
    assert old_path.exists() is False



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


def test_polling_quarantines_bad_update_and_advances_past_it(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    api = FakeTelegramApi()

    def get_updates(**kwargs: object) -> list[dict[str, object]]:
        api.updates_calls.append(dict(kwargs))
        return [
            {
                'update_id': 6001,
                'message': {'message_id': 1, 'date': 1710000000, 'text': 'missing chat'},
            },
            {
                'update_id': 6002,
                'message': {
                    'message_id': 2,
                    'date': 1710000001,
                    'text': 'valid',
                    'chat': {'id': 123, 'type': 'private'},
                    'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice'},
                },
            },
        ]

    api.get_updates = get_updates  # type: ignore[method-assign]
    service = PollingService(db, api)
    service.create_schedule(name='default', interval_seconds=30)

    runs = service.run_due_schedules()

    assert len(runs) == 1
    assert runs[0].ok is False
    assert runs[0].processed_count == 2
    assert runs[0].max_update_id == 6002
    assert 'update 6001: KeyError' in str(runs[0].error)
    assert service.get_schedule('default').last_offset == 6003

    failed = db.query_one('SELECT status, error FROM tg_updates WHERE update_id = ?', (6001,))
    valid = db.query_one('SELECT status, error FROM tg_updates WHERE update_id = ?', (6002,))
    assert failed is not None
    assert failed['status'] == 'error'
    assert 'KeyError' in failed['error']
    assert valid is not None
    assert valid['status'] == 'normalized'
    assert valid['error'] is None


def test_polling_advances_offset_when_observer_hook_fails(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    api = FakeTelegramApi()
    registry = HookRegistry()

    def broken_hook(event: object) -> None:
        raise RuntimeError('observer unavailable')

    registry.register('broken', broken_hook)
    service = PollingService(db, api, hook_registry=registry)
    service.create_schedule(
        name='default',
        interval_seconds=30,
        hook_names=['broken'],
    )

    runs = service.run_due_schedules()

    assert len(runs) == 1
    assert runs[0].ok is False
    assert runs[0].max_update_id == 6001
    assert runs[0].error == 'hook: RuntimeError: observer unavailable'
    assert service.get_schedule('default').last_offset == 6002


def test_poll_schedule_rejects_unknown_hooks_and_invalid_limits(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    service = PollingService(db, FakeTelegramApi())

    with pytest.raises(ValueError, match='unknown polling hook'):
        service.create_schedule(
            name='unknown-hook',
            interval_seconds=30,
            hook_names=['missing'],
        )
    with pytest.raises(ValueError, match='interval_seconds'):
        service.create_schedule(name='bad-interval', interval_seconds=0)
    with pytest.raises(ValueError, match='between 1 and 100'):
        service.create_schedule(name='bad-limit', interval_seconds=30, limit=101)

    assert service.list_schedules() == []


def test_hook_registry_rejects_duplicate_names() -> None:
    registry = HookRegistry()
    registry.register('capture', lambda event: None)

    with pytest.raises(ValueError, match='duplicate polling hook'):
        registry.register('capture', lambda event: None)


def test_concurrent_due_schedule_runs_poll_once(tmp_path: Path) -> None:
    class SlowApi(FakeTelegramApi):
        def get_updates(self, **kwargs: object) -> list[dict[str, object]]:
            time.sleep(0.1)
            return super().get_updates(**kwargs)  # type: ignore[arg-type]

    db = Database(tmp_path / 'state.db')
    db.init_schema()
    api = SlowApi()
    service = PollingService(db, api)
    service.create_schedule(name='default', interval_seconds=30)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: service.run_due_schedules(), range(2)))

    assert len(api.updates_calls) == 1
    assert sum(len(result) for result in results) == 1
    assert db.table_count('tg_poll_schedule_claims') == 0


def test_expired_poll_schedule_claim_can_be_recovered(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    service = PollingService(db, FakeTelegramApi())
    service.create_schedule(name='default', interval_seconds=30)
    db.execute(
        'UPDATE tg_poll_schedules SET next_run_at = ? WHERE name = ?',
        ('2026-01-01T00:00:00+00:00', 'default'),
    )

    first = db.try_claim_poll_schedule(
        'default',
        now_iso='2026-01-01T00:00:00+00:00',
        lease_seconds=30,
    )
    blocked = db.try_claim_poll_schedule(
        'default',
        now_iso='2026-01-01T00:00:10+00:00',
        lease_seconds=30,
    )
    recovered = db.try_claim_poll_schedule(
        'default',
        now_iso='2026-01-01T00:00:31+00:00',
        lease_seconds=30,
    )

    assert first is not None
    assert blocked is None
    assert recovered is not None
    assert recovered != first
    assert db.finish_poll_schedule(
        'default',
        first,
        last_offset=1,
        last_run_at='2026-01-01T00:00:32+00:00',
        next_run_at='2026-01-01T00:01:02+00:00',
    ) is False
    assert db.finish_poll_schedule(
        'default',
        recovered,
        last_offset=2,
        last_run_at='2026-01-01T00:00:32+00:00',
        next_run_at='2026-01-01T00:01:02+00:00',
    ) is True
    assert service.get_schedule('default').last_offset == 2


def test_poll_schedule_claim_renewal_does_not_revive_expired_owner(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    service = PollingService(db, FakeTelegramApi())
    service.create_schedule(name='default', interval_seconds=30)
    db.execute(
        'UPDATE tg_poll_schedules SET next_run_at = ? WHERE name = ?',
        ('2026-01-01T00:00:00+00:00', 'default'),
    )
    token = db.try_claim_poll_schedule(
        'default',
        now_iso='2026-01-01T00:00:00+00:00',
        lease_seconds=10,
    )
    assert token is not None

    assert db.renew_poll_schedule_claim(
        'default',
        token,
        now_iso='2026-01-01T00:00:05+00:00',
        lease_seconds=10,
    ) is True
    assert db.try_claim_poll_schedule(
        'default',
        now_iso='2026-01-01T00:00:11+00:00',
        lease_seconds=10,
    ) is None
    assert db.renew_poll_schedule_claim(
        'default',
        token,
        now_iso='2026-01-01T00:00:16+00:00',
        lease_seconds=10,
    ) is False
    assert db.finish_poll_schedule(
        'default',
        token,
        last_offset=1,
        last_run_at='2026-01-01T00:00:16+00:00',
        next_run_at='2026-01-01T00:00:46+00:00',
    ) is False


def test_poll_schedule_heartbeat_prevents_reclaim_during_long_poll(tmp_path: Path) -> None:
    class BlockingApi(FakeTelegramApi):
        calls = 0

        def get_updates(self, **kwargs: object) -> list[dict[str, object]]:
            type(self).calls += 1
            time.sleep(1.15)
            return super().get_updates(**kwargs)  # type: ignore[arg-type]

    db = Database(tmp_path / 'state.db')
    db.init_schema()
    api = BlockingApi()
    service = PollingService(db, api)
    service.create_schedule(name='default', interval_seconds=30)
    service._poll_schedule_lease_seconds = lambda row: 1.0  # type: ignore[method-assign]
    service._poll_schedule_heartbeat_seconds = lambda lease: 0.1  # type: ignore[method-assign]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service.run_due_schedules)
        time.sleep(1.05)
        second = service.run_due_schedules()
        first_result = first.result(timeout=2)

    assert second == []
    assert len(first_result) == 1
    assert first_result[0].ok is True
    assert BlockingApi.calls == 1
    assert db.table_count('tg_poll_schedule_claims') == 0
    schedule = service.get_schedule('default')
    assert schedule.last_run_at is not None
    assert schedule.next_run_at is not None
    assert (schedule.next_run_at - schedule.last_run_at).total_seconds() >= 29.9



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
