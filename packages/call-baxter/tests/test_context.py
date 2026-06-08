from call_baxter.context import ContextFieldSpec, ContextSpec


def test_context_spec_validates_required_and_optional_fields() -> None:
    spec = ContextSpec(
        required=[ContextFieldSpec(name='chat_id', type='integer', description='Target chat')],
        optional=[ContextFieldSpec(name='text', type='string', description='Message body')],
    )

    assert spec.validate_payload({'chat_id': 7, 'text': 'hi'}) == []
    assert spec.validate_payload({'text': 'hi'}) == ["missing required field: chat_id"]
