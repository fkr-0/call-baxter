from __future__ import annotations


def message_update(*, update_id: int = 1001, text: str = 'hello') -> dict:
    return {
        'update_id': update_id,
        'message': {
            'message_id': 99,
            'date': 1710000000,
            'text': text,
            'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
            'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
        },
    }


def callback_update(*, update_id: int = 1002) -> dict:
    return {
        'update_id': update_id,
        'callback_query': {
            'id': 'cbq-1',
            'chat_instance': 'ci-1',
            'data': 'approve',
            'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
            'message': {
                'message_id': 88,
                'date': 1710000010,
                'text': 'Approve?',
                'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
            },
        },
    }


def media_update(*, update_id: int = 1003) -> dict:
    return {
        'update_id': update_id,
        'message': {
            'message_id': 77,
            'date': 1710000020,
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
