from __future__ import annotations


class FakeTelegramApi:
    def __init__(self, *_args, **_kwargs) -> None:
        self.calls: list[dict[str, object]] = []
        self.sent_messages: list[dict[str, object]] = []
        self.sent_photos: list[dict[str, object]] = []
        self.sent_documents: list[dict[str, object]] = []
        self.edited_messages: list[dict[str, object]] = []
        self.answered_callbacks: list[dict[str, object]] = []
        self.reactions: list[dict[str, object]] = []
        self.deleted_messages: list[dict[str, object]] = []
        self.pinned_messages: list[dict[str, object]] = []
        self.unpinned_messages: list[dict[str, object]] = []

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
        call = {
            'chat_id': chat_id,
            'text': text,
            'reply_to_message_id': reply_to_message_id,
            'reply_markup': reply_markup,
        }
        self.sent_messages.append(call)
        result = {
            'message_id': 999,
            'chat': {'id': chat_id},
            'text': text,
            'reply_to_message_id': reply_to_message_id,
            'reply_markup': reply_markup,
        }
        if reply_markup is not None:
            result['reply_markup'] = reply_markup
        return result

    def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        call = {
            'chat_id': chat_id,
            'message_id': message_id,
            'text': text,
            'reply_markup': reply_markup,
        }
        self.edited_messages.append(call)
        result = {
            'message_id': message_id,
            'chat': {'id': chat_id},
            'text': text,
        }
        if reply_markup is not None:
            result['reply_markup'] = reply_markup
        return result

    def send_photo(self, chat_id, photo, filename, caption=None):
        call = {
            'chat_id': chat_id,
            'photo': photo,
            'filename': filename,
            'caption': caption,
        }
        self.sent_photos.append(call)
        return {'message_id': 1001, 'chat': {'id': chat_id}, **call}

    def send_document(self, chat_id, document, filename, caption=None):
        call = {
            'chat_id': chat_id,
            'document': document,
            'filename': filename,
            'caption': caption,
        }
        self.sent_documents.append(call)
        return {'message_id': 1002, 'chat': {'id': chat_id}, **call}

    def set_message_reaction(self, chat_id, message_id, emoji, is_big=False):
        call = {
            'chat_id': chat_id,
            'message_id': message_id,
            'emoji': emoji,
            'is_big': is_big,
        }
        self.reactions.append(call)
        return call

    def delete_message(self, chat_id, message_id):
        call = {'chat_id': chat_id, 'message_id': message_id}
        self.deleted_messages.append(call)
        return call

    def pin_chat_message(self, chat_id, message_id, disable_notification=False):
        call = {
            'chat_id': chat_id,
            'message_id': message_id,
            'disable_notification': disable_notification,
        }
        self.pinned_messages.append(call)
        return call

    def unpin_chat_message(self, chat_id, message_id):
        call = {'chat_id': chat_id, 'message_id': message_id}
        self.unpinned_messages.append(call)
        return call

    def answer_callback_query(self, callback_query_id, text=None, show_alert=False):
        call = {
            'callback_query_id': callback_query_id,
            'text': text,
            'show_alert': show_alert,
        }
        self.answered_callbacks.append(call)
        return call

    def get_file(self, file_id):
        return {'file_id': file_id, 'file_unique_id': f'uniq-{file_id}', 'file_path': f'documents/{file_id}.bin'}

    def download_file_bytes(self, file_path):
        return b'fake-binary'
