from pathlib import Path

from tg_agent_cli.cli.app import run_cli
from tg_agent_cli.ingest.normalize import ingest_update
from tg_agent_cli.store.db import Database


def test_cli_messages_list_short_output(tmp_path: Path) -> None:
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

    output = run_cli(
        [
            '--database-url',
            str(tmp_path / 'state.db'),
            'messages',
            'list',
            '--chat-ref',
            'chat:-1001234567890',
        ]
    )
    assert 'msg:-1001234567890/9811' in output
    assert 'hello there' in output
