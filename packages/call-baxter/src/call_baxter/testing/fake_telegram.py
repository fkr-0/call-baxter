from __future__ import annotations


class FakeTelegramApi:
    def __init__(self, *_args, **_kwargs) -> None:
        self.calls: list[dict[str, object]] = []

    def get_updates(self, *, offset=None, limit=100, timeout=0, allowed_updates=None):
        self.calls.append(
            {
                'offset': offset,
                'limit': limit,
                'timeout': timeout,
                'allowed_updates': allowed_updates,
            }
        )
        return [
            {
                'update_id': 8001,
                'message': {
                    'message_id': 123,
                    'date': 1710000000,
                    'text': 'from-poller',
                    'chat': {'id': -1001234567890, 'type': 'supergroup', 'title': 'Ops'},
                    'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice', 'username': 'alice'},
                },
            }
        ]

    def send_message(self, chat_id, text, reply_to_message_id=None, reply_markup=None):
        return {
            'message_id': 999,
            'chat': {'id': chat_id},
            'text': text,
            'reply_to_message_id': reply_to_message_id,
            'reply_markup': reply_markup,
        }

    def answer_callback_query(self, callback_query_id, text=None, show_alert=False):
        return {'callback_query_id': callback_query_id, 'text': text, 'show_alert': show_alert}

    def get_file(self, file_id):
        return {'file_id': file_id, 'file_unique_id': f'uniq-{file_id}', 'file_path': f'documents/{file_id}.bin'}

    def download_file_bytes(self, file_path):
        return b'fake-binary'
