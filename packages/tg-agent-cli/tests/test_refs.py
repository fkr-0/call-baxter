import pytest

from tg_agent_cli.errors import RefError
from tg_agent_cli.refs import (
    make_action_ref,
    make_bot_ref,
    make_callback_ref,
    make_chat_ref,
    make_media_ref,
    make_message_ref,
    make_update_ref,
    make_user_ref,
    parse_ref,
)


def test_message_ref_roundtrip() -> None:
    ref = make_message_ref(-100123, 9811)
    parsed = parse_ref(ref)
    assert ref == 'msg:-100123/9811'
    assert parsed.kind == 'msg'
    assert parsed.parts == (-100123, 9811)


def test_simple_ref_builders_and_parser_roundtrip() -> None:
    cases = [
        (make_bot_ref(), 'bot', ('main',)),
        (make_bot_ref('secondary'), 'bot', ('secondary',)),
        (make_update_ref(11), 'upd', (11,)),
        (make_update_ref('latest'), 'upd', ('latest',)),
        (make_chat_ref(-100), 'chat', (-100,)),
        (make_callback_ref('abc'), 'cbq', ('abc',)),
        (make_user_ref(42), 'user', (42,)),
        (make_action_ref(9), 'act', (9,)),
        (make_action_ref('manual'), 'act', ('manual',)),
        (make_media_ref(7), 'media', (7,)),
        (make_media_ref('file-id'), 'media', ('file-id',)),
    ]

    for raw, kind, parts in cases:
        parsed = parse_ref(raw)
        assert parsed.raw == raw
        assert parsed.kind == kind
        assert parsed.parts == parts


@pytest.mark.parametrize('raw', ['plain', 'msg:123', 'unsupported:1'])
def test_parse_ref_rejects_malformed_or_unsupported_refs(raw: str) -> None:
    with pytest.raises(RefError):
        parse_ref(raw)
