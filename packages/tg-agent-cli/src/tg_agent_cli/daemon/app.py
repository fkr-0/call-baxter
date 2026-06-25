from __future__ import annotations

import argparse
import hmac
import os
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..api.client import TelegramBotApi
from ..config import AppSettings
from ..ingest.normalize import MediaPolicy, ingest_update, normalize_storage_mode
from ..services.actions import ActionQueryService, ActionService
from ..services.callbacks import CallbackQueryService
from ..services.media import MediaQueryService
from ..services.messages import MessageQueryService
from ..services.polling import HookRegistry, PollingService
from ..services.status import StatusService
from ..services.updates import UpdateQueryService
from ..store.db import Database


class IngestRequest(BaseModel):
    bot_ref: str = 'bot:main'
    source: str = 'inject'
    update: dict[str, Any]


class WebhookSetRequest(BaseModel):
    url: str
    allowed_updates: list[str] = Field(default_factory=list)


class SendTextRequest(BaseModel):
    chat_ref: str
    text: str


class SendFileRequest(BaseModel):
    chat_ref: str
    file_path: str
    caption: str | None = None


class ReplyRequest(BaseModel):
    message_ref: str
    text: str


class ReactRequest(BaseModel):
    message_ref: str
    emoji: str
    is_big: bool = False


class AckRequest(BaseModel):
    callback_ref: str
    text: str | None = None
    alert: bool = False


class DeleteRequest(BaseModel):
    message_ref: str


class PinRequest(BaseModel):
    message_ref: str
    disable_notification: bool = False


class PollOnceRequest(BaseModel):
    timeout_seconds: int = 20
    limit: int = 100
    allowed_updates: list[str] = Field(default_factory=list)
    source: str = 'poll-manual'
    hook_names: list[str] = Field(default_factory=list)


class PollScheduleCreateRequest(BaseModel):
    name: str
    interval_seconds: int
    timeout_seconds: int = 20
    limit: int = 100
    allowed_updates: list[str] = Field(default_factory=list)
    hook_names: list[str] = Field(default_factory=list)
    source: str = 'poll-schedule'
    enabled: bool = True


def _read_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    prefix = 'Bearer '
    if not authorization.startswith(prefix):
        return None
    return authorization[len(prefix) :].strip()


def _require_bearer_auth(authorization: str | None, expected_token: str | None) -> None:
    if not expected_token:
        return
    provided = _read_bearer_token(authorization)
    if provided is None:
        raise HTTPException(status_code=401, detail='Missing bearer token')
    if not hmac.compare_digest(provided, expected_token):
        raise HTTPException(status_code=403, detail='Invalid token')



def create_app(
    database_url: str | None = None,
    bot_token: str | None = None,
    api_base: str = 'https://api.telegram.org',
    media_storage_mode: str | None = None,
    media_base_dir: str | None = None,
) -> FastAPI:
    base_settings = AppSettings(
        database_url=database_url or AppSettings().database_url,
        bot_token=bot_token,
        api_base=api_base,
    )
    db = Database(base_settings.database_url)
    db.init_schema()
    media_policy = MediaPolicy(
        storage_mode=normalize_storage_mode(media_storage_mode or base_settings.media.storage_mode),
        base_dir=Path(media_base_dir or base_settings.media.base_dir),
    )
    hooks = HookRegistry()
    from .. import __version__
    app = FastAPI(title='tg-agent-cli-daemon', version=__version__)
    ingress_token = os.getenv('CALL_BAXTER_INGRESS_TOKEN')

    @app.middleware('http')
    async def require_configured_bearer_token(request: Request, call_next):
        if request.url.path.startswith('/v1/'):
            try:
                _require_bearer_auth(request.headers.get('Authorization'), ingress_token)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={'detail': exc.detail})
        return await call_next(request)

    def api_client() -> TelegramBotApi | None:
        return TelegramBotApi(base_settings.bot_token, base_settings.api_base) if base_settings.bot_token else None

    def require_api() -> TelegramBotApi:
        api = api_client()
        if api is None:
            raise HTTPException(status_code=400, detail='bot_token is required for live Telegram API commands')
        return api

    def polling_service(require_live_api: bool) -> PollingService:
        api = require_api() if require_live_api else api_client() or TelegramBotApi('offline', base_settings.api_base)
        return PollingService(db, api, hook_registry=hooks, media_policy=media_policy)

    @app.get('/v1/status')
    def get_status(live: bool = False) -> Any:
        return StatusService(db, api_client()).get_status(live=live)

    @app.get('/v1/webhook')
    def get_webhook() -> Any:
        return StatusService(db, require_api()).get_webhook_status()

    @app.post('/v1/webhook')
    def post_webhook(body: WebhookSetRequest) -> Any:
        return require_api().set_webhook(body.url, body.allowed_updates or None)

    @app.delete('/v1/webhook')
    def delete_webhook(drop_pending_updates: bool = False) -> Any:
        return require_api().delete_webhook(drop_pending_updates=drop_pending_updates)

    @app.post('/v1/updates/ingest')
    def post_ingest(body: IngestRequest) -> dict[str, str]:
        return {
            'ref': ingest_update(
                db,
                bot_ref=body.bot_ref,
                source=body.source,
                update=body.update,
                api=api_client(),
                media_policy=media_policy,
            )
        }

    @app.get('/v1/chats')
    def get_chats(search: str | None = None, type: str | None = None, limit: int = 100) -> dict[str, Any]:
        return {'items': MessageQueryService(db).list_chats(search=search, type_filter=type, limit=limit)}

    @app.get('/v1/chats/{chat_ref:path}')
    def get_chat(chat_ref: str) -> Any:
        try:
            return MessageQueryService(db).get_chat(chat_ref)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get('/v1/messages')
    def get_messages(chat_ref: str | None = None, search: str | None = None, media_kind: str | None = None, limit: int = 100) -> dict[str, Any]:
        return {'items': MessageQueryService(db).list_messages(chat_ref=chat_ref, search=search, media_kind=media_kind, limit=limit)}

    @app.get('/v1/messages/{message_ref:path}')
    def get_message(message_ref: str) -> Any:
        try:
            return {
                'message': MessageQueryService(db).get_message(message_ref),
                'entities': MessageQueryService(db).list_entities(message_ref),
                'media': MediaQueryService(db).list_media(message_ref=message_ref),
                'callbacks': CallbackQueryService(db).list_callbacks(message_ref=message_ref),
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get('/v1/updates')
    def get_updates(kind: str | None = None, source: str | None = None, status: str | None = None, limit: int = 100) -> dict[str, Any]:
        return {'items': UpdateQueryService(db).list_updates(kind=kind, source=source, status=status, limit=limit)}

    @app.get('/v1/updates/{update_ref:path}')
    def get_update(update_ref: str) -> Any:
        try:
            return UpdateQueryService(db).get_update(update_ref)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get('/v1/callbacks')
    def get_callbacks(message_ref: str | None = None, answered: bool | None = None, limit: int = 100) -> dict[str, Any]:
        return {'items': CallbackQueryService(db).list_callbacks(message_ref=message_ref, answered=answered, limit=limit)}

    @app.get('/v1/callbacks/{callback_ref:path}')
    def get_callback(callback_ref: str) -> Any:
        try:
            return CallbackQueryService(db).get_callback(callback_ref)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get('/v1/media')
    def get_media(message_ref: str | None = None, chat_ref: str | None = None, media_kind: str | None = None, download_status: str | None = None, limit: int = 100) -> dict[str, Any]:
        return {
            'items': MediaQueryService(db).list_media(
                message_ref=message_ref,
                chat_ref=chat_ref,
                media_kind=media_kind,
                download_status=download_status,
                limit=limit,
            )
        }

    @app.get('/v1/media/{media_ref:path}')
    def get_media_item(media_ref: str) -> Any:
        try:
            return MediaQueryService(db).get_media(media_ref)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get('/v1/actions')
    def get_actions(subject_ref: str | None = None, action_kind: str | None = None, limit: int = 100) -> dict[str, Any]:
        return {'items': ActionQueryService(db).list_actions(subject_ref=subject_ref, action_kind=action_kind, limit=limit)}

    @app.get('/v1/actions/{action_ref:path}')
    def get_action(action_ref: str) -> Any:
        try:
            return ActionQueryService(db).get_action(action_ref)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post('/v1/actions/send-text')
    def post_send_text(body: SendTextRequest) -> Any:
        return ActionService(db, require_api()).send_text(body.chat_ref, body.text)

    @app.post('/v1/actions/send-photo')
    def post_send_photo(body: SendFileRequest) -> Any:
        return ActionService(db, require_api()).send_photo(body.chat_ref, body.file_path, body.caption)

    @app.post('/v1/actions/send-document')
    def post_send_document(body: SendFileRequest) -> Any:
        return ActionService(db, require_api()).send_document(body.chat_ref, body.file_path, body.caption)

    @app.post('/v1/actions/reply')
    def post_reply(body: ReplyRequest) -> Any:
        return ActionService(db, require_api()).reply(body.message_ref, body.text)

    @app.post('/v1/actions/react')
    def post_react(body: ReactRequest) -> Any:
        return ActionService(db, require_api()).react(body.message_ref, body.emoji, body.is_big)

    @app.post('/v1/actions/ack')
    def post_ack(body: AckRequest) -> Any:
        return ActionService(db, require_api()).ack(body.callback_ref, body.text, body.alert)

    @app.post('/v1/actions/delete')
    def post_delete(body: DeleteRequest) -> Any:
        return ActionService(db, require_api()).delete(body.message_ref)

    @app.post('/v1/actions/pin')
    def post_pin(body: PinRequest) -> Any:
        return ActionService(db, require_api()).pin(body.message_ref, body.disable_notification)

    @app.post('/v1/actions/unpin')
    def post_unpin(body: DeleteRequest) -> Any:
        return ActionService(db, require_api()).unpin(body.message_ref)

    @app.post('/v1/poll/once')
    def post_poll_once(body: PollOnceRequest) -> Any:
        service = polling_service(require_live_api=True)
        return service.run_once(
            timeout_seconds=body.timeout_seconds,
            limit=body.limit,
            allowed_updates=body.allowed_updates or None,
            source=body.source,
            hook_names=body.hook_names,
        )

    @app.get('/v1/poll/schedules')
    def get_poll_schedules() -> dict[str, Any]:
        return {'items': polling_service(require_live_api=False).list_schedules()}

    @app.post('/v1/poll/schedules')
    def post_poll_schedule(body: PollScheduleCreateRequest) -> Any:
        return polling_service(require_live_api=False).create_schedule(
            name=body.name,
            interval_seconds=body.interval_seconds,
            timeout_seconds=body.timeout_seconds,
            limit=body.limit,
            allowed_updates=body.allowed_updates or None,
            hook_names=body.hook_names or None,
            source=body.source,
            enabled=body.enabled,
        )

    @app.post('/v1/poll/schedules/run-due')
    def post_run_due() -> Any:
        return {'items': polling_service(require_live_api=True).run_due_schedules()}

    @app.get('/v1/poll/runs')
    def get_poll_runs(schedule_name: str | None = None, limit: int = 50) -> dict[str, Any]:
        return {'items': polling_service(require_live_api=False).list_runs(schedule_name=schedule_name, limit=limit)}

    @app.get('/healthz')
    def healthz() -> dict[str, str]:
        return {'status': 'ok'}

    return app



def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='tg-daemon')
    parser.add_argument('--database-url', default=AppSettings().database_url)
    parser.add_argument('--bot-token', default=None)
    parser.add_argument('--api-base', default='https://api.telegram.org')
    parser.add_argument('--media-storage-mode', default=AppSettings().media.storage_mode)
    parser.add_argument('--media-base-dir', default=AppSettings().media.base_dir)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', default=8942, type=int)
    args = parser.parse_args(argv)
    uvicorn.run(
        create_app(args.database_url, args.bot_token, args.api_base, args.media_storage_mode, args.media_base_dir),
        host=args.host,
        port=args.port,
    )
    return 0
