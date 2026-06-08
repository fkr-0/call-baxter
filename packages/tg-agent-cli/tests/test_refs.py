from tg_agent_cli.refs import parse_ref, make_message_ref


def test_message_ref_roundtrip() -> None:
    ref = make_message_ref(-100123, 9811)
    parsed = parse_ref(ref)
    assert ref == 'msg:-100123/9811'
    assert parsed.kind == 'msg'
    assert parsed.parts == (-100123, 9811)
