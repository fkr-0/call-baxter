from pathlib import Path

import pytest

from tg_agent_cli.ingest.normalize import ingest_update
from tg_agent_cli.ingest.normalize import MediaPolicy
from tg_agent_cli.services.media import MediaQueryService
from tg_agent_cli.services.messages import MessageQueryService
from tg_agent_cli.store.db import Database


def test_ingest_message_creates_chat_and_message_rows(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()

    ingest_update(
        db,
        bot_ref='bot:main',
        source='inject',
        update={
            'update_id': 443201,
            'message': {
                'message_id': 9811,
                'date': 1710000000,
                'text': 'hello there',
                'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
            },
        },
    )

    svc = MessageQueryService(db)
    rows = svc.list_messages(chat_ref='chat:-1001234567890')
    assert len(rows) == 1
    assert rows[0].ref == 'msg:-1001234567890/9811'
    assert rows[0].text_preview == 'hello there'

    chat = svc.get_chat('chat:-1001234567890')
    assert chat.title == 'Ops'


def test_query_service_rejects_negative_or_unbounded_limits(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    svc = MessageQueryService(db)

    with pytest.raises(ValueError, match='limit must be between 1 and 1000'):
        svc.list_messages(limit=-1)
    with pytest.raises(ValueError, match='limit must be between 1 and 1000'):
        svc.list_chats(limit=1001)


def test_stale_original_delivery_does_not_overwrite_newer_edit(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    edited = {
        'update_id': 2002,
        'edited_message': {
            'message_id': 77,
            'date': 1710000000,
            'edit_date': 1710000100,
            'text': 'new text',
            'entities': [{'type': 'bold', 'offset': 0, 'length': 3}],
            'chat': {'id': 123, 'type': 'private'},
            'document': {
                'file_id': 'new-file',
                'file_unique_id': 'new-unique',
                'file_name': 'new.txt',
            },
        },
    }
    stale_original = {
        'update_id': 2001,
        'message': {
            'message_id': 77,
            'date': 1710000000,
            'text': 'old text',
            'entities': [{'type': 'italic', 'offset': 0, 'length': 3}],
            'chat': {'id': 123, 'type': 'private'},
            'document': {
                'file_id': 'old-file',
                'file_unique_id': 'old-unique',
                'file_name': 'old.txt',
            },
        },
    }

    ingest_update(
        db,
        bot_ref='bot:main',
        source='webhook',
        update=edited,
        media_policy=MediaPolicy(storage_mode='skip'),
    )
    ingest_update(
        db,
        bot_ref='bot:main',
        source='webhook-retry',
        update=stale_original,
        media_policy=MediaPolicy(storage_mode='skip'),
    )

    service = MessageQueryService(db)
    message = service.get_message('msg:123/77')
    entities = service.list_entities('msg:123/77')
    media = MediaQueryService(db).list_media(message_ref='msg:123/77')

    assert message.text == 'new text'
    assert message.raw_message['edit_date'] == 1710000100
    assert [entity.entity_type for entity in entities] == ['bold']
    assert [item.telegram_file_id for item in media] == ['new-file']
    assert db.table_count('tg_updates') == 2
