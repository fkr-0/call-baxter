from __future__ import annotations

from pathlib import Path

from tg_agent_cli.services.callbacks import CallbackQueryService
from tg_agent_cli.services.media import MediaQueryService
from tg_agent_cli.services.messages import MessageQueryService
from tg_agent_cli.store.db import Database


def projection_counts(tg_db: Path, *, chat_ref: str = 'chat:-1001234567890') -> dict[str, int]:
    db = Database(tg_db)
    messages = MessageQueryService(db).list_messages(chat_ref=chat_ref)
    callbacks = CallbackQueryService(db).list_callbacks()
    media = MediaQueryService(db).list_media()
    return {'messages': len(messages), 'callbacks': len(callbacks), 'media': len(media)}
