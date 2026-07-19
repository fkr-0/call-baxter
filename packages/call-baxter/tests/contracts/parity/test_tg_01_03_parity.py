from __future__ import annotations

import types

from tests.contracts.fixtures.projection_assertions import projection_counts
from tests.contracts.fixtures.runtime_factory import build_telegram_runtime
from tests.contracts.fixtures.telegram_updates import callback_update, media_update, message_update


def test_tg_01_webhook_idempotency_no_duplicate_projection_effects(tmp_path):
    tg_db = tmp_path / 'tg.db'
    runtime = build_telegram_runtime(tmp_path, tg_db=tg_db)
    update = message_update(update_id=1001, text='hello')

    first = runtime.run_ingress('telegram.update', update)
    second = runtime.run_ingress('telegram.update', update)

    assert first.emitted_refs
    assert second.emitted_refs
    counts = projection_counts(tg_db)
    assert counts['messages'] == 1


def test_tg_02_polling_offset_continuity_uses_projection_checkpoint(tmp_path):
    class OffsetAwareFakeApi:
        calls: list[dict] = []

        def get_updates(self, *, offset=None, limit=100, timeout=0, allowed_updates=None):
            self.__class__.calls.append({'offset': offset, 'limit': limit, 'timeout': timeout})
            if offset is not None and offset > 8001:
                return []
            return [message_update(update_id=8001, text='from-poller')]

        def send_message(self, chat_id, text, reply_to_message_id=None, reply_markup=None):
            return {'message_id': 999, 'chat': {'id': chat_id}, 'text': text}

        def answer_callback_query(self, callback_query_id, text=None, show_alert=False):
            return {'callback_query_id': callback_query_id, 'text': text, 'show_alert': show_alert}

    mod = types.ModuleType('tests_offset_aware_api')
    mod.OffsetAwareFakeApi = OffsetAwareFakeApi
    import sys

    sys.modules[mod.__name__] = mod

    tg_db = tmp_path / 'tg.db'
    runtime = build_telegram_runtime(
        tmp_path,
        tg_db=tg_db,
        api_factory='tests_offset_aware_api:OffsetAwareFakeApi',
    )

    first = runtime.run_poller('telegram.updates')
    second = runtime.run_poller('telegram.updates')

    assert first.emitted_refs
    assert second.emitted_refs == []
    assert OffsetAwareFakeApi.calls[0]['offset'] is None
    assert OffsetAwareFakeApi.calls[1]['offset'] == 8002
    assert projection_counts(tg_db)['messages'] == 1


def test_tg_03_event_normalization_core_kinds(tmp_path):
    tg_db = tmp_path / 'tg.db'
    runtime = build_telegram_runtime(tmp_path, tg_db=tg_db)

    runtime.run_ingress('telegram.update', message_update(update_id=1001))
    runtime.run_ingress('telegram.update', callback_update(update_id=1002))
    runtime.run_ingress('telegram.update', media_update(update_id=1003))

    msg_events = runtime.list_events(kind='telegram.message.new')
    callback_events = runtime.list_events(kind='telegram.callback_query.new')
    media_events = runtime.list_events(kind='telegram.media.present')

    assert msg_events
    assert callback_events
    assert media_events
    assert msg_events[0]['attrs']['chat_id'] == -1001234567890
    assert 'callback_query_id' in callback_events[0]['attrs']
    assert media_events[0]['attrs']['media_kind'] == 'document'
