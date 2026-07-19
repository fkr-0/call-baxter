from tg_agent_cli.cb_bridge import build_cb_events


def test_build_cb_events_emits_callback_and_message_without_update_incoming() -> None:
    events = build_cb_events(
        {
            'update_id': 1,
            'callback_query': {
                'id': 'cbq-1',
                'data': 'approve',
                'from': {'id': 42, 'is_bot': False, 'first_name': 'Alice'},
                'message': {
                    'message_id': 77,
                    'date': 1710000000,
                    'text': 'hello',
                    'chat': {'id': 123, 'type': 'private'},
                },
            },
        }
    )

    kinds = [event['kind'] for event in events]
    assert 'telegram.update.incoming' not in kinds
    assert 'telegram.callback_query.new' in kinds
    assert 'telegram.message.new' in kinds
    callback = next(event for event in events if event['kind'] == 'telegram.callback_query.new')
    assert callback['attrs']['from_user_id'] == 42
    assert callback['attrs']['chat_id'] == 123


def test_build_cb_events_omits_missing_optional_callback_context() -> None:
    events = build_cb_events(
        {
            'update_id': 2,
            'callback_query': {
                'id': 'inline-cbq',
                'data': 'approve',
                'inline_message_id': 'inline-message',
            },
        }
    )

    callback = next(event for event in events if event['kind'] == 'telegram.callback_query.new')
    assert 'from_user_id' not in callback['attrs']
    assert 'chat_id' not in callback['attrs']
    assert 'message_id' not in callback['attrs']
