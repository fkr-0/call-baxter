from __future__ import annotations

from pathlib import Path

from ..api.client import TelegramBotApi
from ..domain.models import ActionDetail, ActionResult, ActionSummary
from ..refs import parse_ref
from ..store.db import Database
from .parsing import parse_dt, parse_json_field, validate_limit


class ActionQueryService:
    def __init__(self, db: Database):
        self.db = db

    def list_actions(self, *, subject_ref: str | None = None, action_kind: str | None = None, limit: int = 100) -> list[ActionSummary]:
        validate_limit(limit)
        sql = 'SELECT ref, action_kind, ok, subject_ref, created_at, finished_at, error FROM tg_actions'
        clauses: list[str] = []
        params: list[object] = []
        if subject_ref:
            clauses.append('subject_ref = ?')
            params.append(subject_ref)
        if action_kind:
            clauses.append('action_kind = ?')
            params.append(action_kind)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY created_at DESC LIMIT ?'
        params.append(limit)
        rows = self.db.query_all(sql, tuple(params))
        return [
            ActionSummary(
                ref=row['ref'],
                action_kind=row['action_kind'],
                ok=bool(row['ok']) if row['ok'] is not None else None,
                subject_ref=row['subject_ref'],
                created_at=parse_dt(row['created_at']),
                finished_at=parse_dt(row['finished_at']),
                error=row['error'],
            )
            for row in rows
        ]

    def get_action(self, action_ref: str) -> ActionDetail:
        row = self.db.query_one(
            'SELECT ref, action_kind, ok, subject_ref, request, response, error, created_at, finished_at FROM tg_actions WHERE ref = ?',
            (action_ref,),
        )
        if row is None:
            raise KeyError(action_ref)
        return ActionDetail(
            ref=row['ref'],
            action_kind=row['action_kind'],
            ok=bool(row['ok']) if row['ok'] is not None else None,
            subject_ref=row['subject_ref'],
            request=parse_json_field(row['request'], field_name='request', record_ref=row['ref']),
            response=parse_json_field(row['response'], field_name='response', record_ref=row['ref']) if row['response'] else None,
            error=row['error'],
            created_at=parse_dt(row['created_at']),
            finished_at=parse_dt(row['finished_at']),
        )


class ActionService:
    def __init__(self, db: Database, api: TelegramBotApi, bot_ref: str = 'bot:main'):
        self.db = db
        self.api = api
        self.bot_ref = bot_ref
        self.bot_id = db.ensure_bot(bot_ref, token_hint='configured')

    def _finish(self, ref: str, action_kind: str, subject_ref: str | None, call) -> ActionResult:
        try:
            response = call()
            self.db.finish_action(ref, True, response=response)
            return ActionResult(ref=ref, action_kind=action_kind, ok=True, subject_ref=subject_ref, response=response)
        except Exception as exc:
            self.db.finish_action(ref, False, error=str(exc))
            return ActionResult(ref=ref, action_kind=action_kind, ok=False, subject_ref=subject_ref, error=str(exc))

    def send_text(self, chat_ref: str, text: str) -> ActionResult:
        chat_id = int(parse_ref(chat_ref).parts[0])
        payload = {'chat_ref': chat_ref, 'text': text}
        ref = self.db.record_action(self.bot_id, 'send_text', chat_ref, payload)
        return self._finish(ref, 'send_text', chat_ref, lambda: self.api.send_message(chat_id=chat_id, text=text))

    def send_photo(self, chat_ref: str, file_path: str, caption: str | None = None) -> ActionResult:
        chat_id = int(parse_ref(chat_ref).parts[0])
        path = Path(file_path)
        payload = {'chat_ref': chat_ref, 'file_path': str(path), 'caption': caption}
        ref = self.db.record_action(self.bot_id, 'send_photo', chat_ref, payload)
        return self._finish(
            ref,
            'send_photo',
            chat_ref,
            lambda: self.api.send_photo(chat_id=chat_id, photo=path.read_bytes(), filename=path.name, caption=caption),
        )

    def send_document(self, chat_ref: str, file_path: str, caption: str | None = None) -> ActionResult:
        chat_id = int(parse_ref(chat_ref).parts[0])
        path = Path(file_path)
        payload = {'chat_ref': chat_ref, 'file_path': str(path), 'caption': caption}
        ref = self.db.record_action(self.bot_id, 'send_document', chat_ref, payload)
        return self._finish(
            ref,
            'send_document',
            chat_ref,
            lambda: self.api.send_document(chat_id=chat_id, document=path.read_bytes(), filename=path.name, caption=caption),
        )

    def reply(self, message_ref: str, text: str) -> ActionResult:
        parsed = parse_ref(message_ref)
        chat_id, message_id = int(parsed.parts[0]), int(parsed.parts[1])
        payload = {'message_ref': message_ref, 'text': text}
        ref = self.db.record_action(self.bot_id, 'reply', message_ref, payload)
        return self._finish(
            ref,
            'reply',
            message_ref,
            lambda: self.api.send_message(chat_id=chat_id, text=text, reply_to_message_id=message_id),
        )

    def react(self, message_ref: str, emoji: str, is_big: bool = False) -> ActionResult:
        parsed = parse_ref(message_ref)
        chat_id, message_id = int(parsed.parts[0]), int(parsed.parts[1])
        payload = {'message_ref': message_ref, 'emoji': emoji, 'is_big': is_big}
        ref = self.db.record_action(self.bot_id, 'react', message_ref, payload)
        return self._finish(
            ref,
            'react',
            message_ref,
            lambda: self.api.set_message_reaction(chat_id=chat_id, message_id=message_id, emoji=emoji, is_big=is_big),
        )

    def ack(self, callback_ref: str, text: str | None = None, alert: bool = False) -> ActionResult:
        callback_id = str(parse_ref(callback_ref).parts[0])
        payload = {'callback_ref': callback_ref, 'text': text, 'alert': alert}
        ref = self.db.record_action(self.bot_id, 'ack', callback_ref, payload)
        return self._finish(
            ref,
            'ack',
            callback_ref,
            lambda: self.api.answer_callback_query(callback_query_id=callback_id, text=text, show_alert=alert),
        )

    def delete(self, message_ref: str) -> ActionResult:
        parsed = parse_ref(message_ref)
        chat_id, message_id = int(parsed.parts[0]), int(parsed.parts[1])
        payload = {'message_ref': message_ref}
        ref = self.db.record_action(self.bot_id, 'delete', message_ref, payload)
        return self._finish(
            ref,
            'delete',
            message_ref,
            lambda: self.api.delete_message(chat_id=chat_id, message_id=message_id),
        )

    def pin(self, message_ref: str, disable_notification: bool = False) -> ActionResult:
        parsed = parse_ref(message_ref)
        chat_id, message_id = int(parsed.parts[0]), int(parsed.parts[1])
        payload = {'message_ref': message_ref, 'disable_notification': disable_notification}
        ref = self.db.record_action(self.bot_id, 'pin', message_ref, payload)
        return self._finish(
            ref,
            'pin',
            message_ref,
            lambda: self.api.pin_chat_message(chat_id=chat_id, message_id=message_id, disable_notification=disable_notification),
        )

    def unpin(self, message_ref: str) -> ActionResult:
        parsed = parse_ref(message_ref)
        chat_id, message_id = int(parsed.parts[0]), int(parsed.parts[1])
        payload = {'message_ref': message_ref}
        ref = self.db.record_action(self.bot_id, 'unpin', message_ref, payload)
        return self._finish(
            ref,
            'unpin',
            message_ref,
            lambda: self.api.unpin_chat_message(chat_id=chat_id, message_id=message_id),
        )
