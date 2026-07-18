from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import tg_agent_cli.ingest.normalize as normalize_module
from tg_agent_cli.ingest.normalize import MediaPolicy, ingest_update
from tg_agent_cli.store.db import Database


def test_database_enforces_foreign_keys_and_uses_wal(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()

    with db.connect() as conn:
        assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
        assert conn.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal'
        assert conn.execute('PRAGMA busy_timeout').fetchone()[0] >= 5000

    db.execute('CREATE TABLE fk_parent (id INTEGER PRIMARY KEY)')
    db.execute(
        'CREATE TABLE fk_child (parent_id INTEGER NOT NULL REFERENCES fk_parent(id))'
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute('INSERT INTO fk_child (parent_id) VALUES (?)', (999,))


def test_concurrent_database_initialization_is_safe(tmp_path: Path) -> None:
    path = tmp_path / 'state.db'

    with ThreadPoolExecutor(max_workers=8) as pool:
        databases = list(pool.map(lambda _: Database(path), range(16)))
        list(pool.map(lambda database: database.init_schema(), databases))

    assert databases[0].table_count('tg_updates') == 0
    with databases[0].connect() as conn:
        assert conn.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal'


def test_database_rolls_back_failed_connection_block(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    db.execute('CREATE TABLE tx_test (value TEXT NOT NULL)')

    with pytest.raises(RuntimeError, match='abort transaction'):
        with db.connect() as conn:
            conn.execute('INSERT INTO tx_test (value) VALUES (?)', ('uncommitted',))
            raise RuntimeError('abort transaction')

    row = db.query_one('SELECT COUNT(*) AS count FROM tx_test')
    assert row is not None
    assert row['count'] == 0


def test_nested_helpers_share_atomic_transaction(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    db.execute('CREATE TABLE tx_nested (value TEXT NOT NULL)')

    with pytest.raises(RuntimeError, match='abort nested transaction'):
        with db.transaction():
            db.execute('INSERT INTO tx_nested (value) VALUES (?)', ('first',))
            assert db.query_one('SELECT COUNT(*) AS count FROM tx_nested')['count'] == 1
            raise RuntimeError('abort nested transaction')

    assert db.query_one('SELECT COUNT(*) AS count FROM tx_nested')['count'] == 0


def test_ingest_rolls_back_projection_and_prepared_file_on_late_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    media_root = tmp_path / 'media'

    class InspectingApi:
        def get_file(self, file_id: str) -> dict[str, str]:
            assert db._active_connection() is None
            return {'file_path': f'documents/{file_id}.pdf'}

        def download_file_bytes(self, file_path: str) -> bytes:
            assert db._active_connection() is None
            return b'prepared-before-transaction'

    original_store = normalize_module._store_media_payload

    def fail_after_media_store(*args, **kwargs) -> None:
        original_store(*args, **kwargs)
        raise RuntimeError('late projection failure')

    monkeypatch.setattr(normalize_module, '_store_media_payload', fail_after_media_store)

    with pytest.raises(RuntimeError, match='late projection failure'):
        ingest_update(
            db,
            bot_ref='bot:main',
            source='test',
            update={
                'update_id': 9001,
                'message': {
                    'message_id': 44,
                    'date': 1710000000,
                    'caption': 'atomic projection',
                    'chat': {'id': 123, 'type': 'private'},
                    'document': {
                        'file_id': 'doc-atomic',
                        'file_unique_id': 'doc-atomic-unique',
                        'file_name': 'atomic.pdf',
                        'mime_type': 'application/pdf',
                    },
                },
            },
            api=InspectingApi(),  # type: ignore[arg-type]
            media_policy=MediaPolicy(storage_mode='file', base_dir=media_root),
        )

    for table in ('tg_bots', 'tg_updates', 'tg_chats', 'tg_messages', 'tg_message_media'):
        assert db.table_count(table) == 0
    assert not [path for path in media_root.rglob('*') if path.is_file()]


def test_rollback_cleanup_preserves_file_referenced_by_committed_projection(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    media_root = tmp_path / 'media'

    class Api:
        def get_file(self, file_id: str) -> dict[str, str]:
            return {'file_path': f'documents/{file_id}.pdf'}

        def download_file_bytes(self, file_path: str) -> bytes:
            return b'shared-file'

    ingest_update(
        db,
        bot_ref='bot:main',
        source='test',
        update={
            'update_id': 9002,
            'message': {
                'message_id': 45,
                'date': 1710000000,
                'caption': 'shared projection file',
                'chat': {'id': 123, 'type': 'private'},
                'document': {
                    'file_id': 'doc-shared',
                    'file_unique_id': 'doc-shared-unique',
                    'file_name': 'shared.pdf',
                    'mime_type': 'application/pdf',
                },
            },
        },
        api=Api(),  # type: ignore[arg-type]
        media_policy=MediaPolicy(storage_mode='file', base_dir=media_root),
    )
    row = db.query_one(
        'SELECT local_path FROM tg_message_media WHERE message_ref = ?',
        ('msg:123/45',),
    )
    assert row is not None
    shared_path = Path(str(row['local_path']))
    assert shared_path.exists()
    shared_stat = shared_path.stat()

    normalize_module._cleanup_prepared_media(
        db,
        [],
        [
            normalize_module.FinalizedMediaFile(
                path=shared_path,
                device=shared_stat.st_dev,
                inode=shared_stat.st_ino,
            )
        ],
    )

    assert shared_path.exists()


def test_rollback_cleanup_does_not_delete_replacement_from_another_worker(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    target = tmp_path / 'media' / 'shared.bin'
    target.parent.mkdir(parents=True)
    target.write_bytes(b'first-worker')
    first_stat = target.stat()
    finalized = normalize_module.FinalizedMediaFile(
        path=target,
        device=first_stat.st_dev,
        inode=first_stat.st_ino,
    )

    replacement = target.with_suffix('.replacement')
    replacement.write_bytes(b'second-worker')
    replacement.replace(target)
    second_stat = target.stat()
    assert (second_stat.st_dev, second_stat.st_ino) != (
        finalized.device,
        finalized.inode,
    )

    normalize_module._cleanup_finalized_media_files(db, [finalized])

    assert target.read_bytes() == b'second-worker'


def test_best_effort_file_cleanup_keeps_file_when_reference_check_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    path = tmp_path / 'media' / 'unknown.bin'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'keep-me')

    def fail_query(*args: object, **kwargs: object):
        raise sqlite3.OperationalError('database unavailable')

    monkeypatch.setattr(db, 'query_one', fail_query)

    normalize_module._cleanup_obsolete_media_files(db, [str(path)])

    assert path.read_bytes() == b'keep-me'


def test_action_reference_assignment_is_atomic(tmp_path: Path, monkeypatch) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    bot_id = db.ensure_bot('bot:main')

    def fail_ref(value: object) -> str:
        raise RuntimeError('reference generation failed')

    monkeypatch.setattr('tg_agent_cli.store.db.make_action_ref', fail_ref)

    with pytest.raises(RuntimeError, match='reference generation failed'):
        db.record_action(bot_id, 'send_text', 'chat:1', {'text': 'hello'})

    assert db.table_count('tg_actions') == 0


def test_poll_run_reference_assignment_is_atomic(tmp_path: Path, monkeypatch) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()

    def fail_ref(value: object) -> str:
        raise RuntimeError('reference generation failed')

    monkeypatch.setattr('tg_agent_cli.store.db.make_action_ref', fail_ref)

    with pytest.raises(RuntimeError, match='reference generation failed'):
        db.record_poll_run('default', db.now())

    assert db.table_count('tg_poll_runs') == 0
