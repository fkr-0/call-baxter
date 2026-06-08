from pathlib import Path

from tg_agent_cli.ingest.normalize import ingest_update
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
