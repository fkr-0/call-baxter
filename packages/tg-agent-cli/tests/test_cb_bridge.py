from tg_agent_cli.cb_bridge import build_cb_events


def test_build_cb_events_emits_callback_and_message_without_update_incoming() -> None:
    events = build_cb_events(
        {
            'update_id': 1,
            'callback_query': {
                'id': 'cbq-1',
                'data': 'approve',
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
