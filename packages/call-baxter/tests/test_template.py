from __future__ import annotations

from datetime import datetime, timezone

import pytest

from call_baxter.models import ActionResult, EventEnvelope
from call_baxter.template import render_payload, render_rule_variables


def _event() -> EventEnvelope:
    return EventEnvelope(
        source='telegram',
        kind='telegram.message',
        subject_ref='tg-message:1',
        occurred_at=datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc),
        attrs={
            'message_id': 123,
            'text': 'hello',
            'chat': {'id': 99, 'type': 'private'},
        },
    )


def test_render_payload_preserves_exact_non_string_types_from_event_attrs() -> None:
    payload = {
        'kind': '{{ event.kind }}',
        'source': '{{ event.source }}',
        'subject': '{{ event.subject_ref }}',
        'message_id': '{{ event.attrs.message_id }}',
        'chat': '{{ event.attrs.chat }}',
        'nested': ['{{ event.attrs.text }}', {'unchanged': 7}],
    }

    assert render_payload(payload, _event()) == {
        'kind': 'telegram.message',
        'source': 'telegram',
        'subject': 'tg-message:1',
        'message_id': 123,
        'chat': {'id': 99, 'type': 'private'},
        'nested': ['hello', {'unchanged': 7}],
    }


def test_render_payload_interpolates_known_values_and_leaves_unknown_templates() -> None:
    rendered = render_payload(
        'event={{ event.kind }} text={{ event.attrs.text }} missing={{ event.attrs.missing }}',
        _event(),
    )

    assert rendered == 'event=telegram.message text=hello missing={{ event.attrs.missing }}'


def test_render_payload_uses_action_result_for_exact_and_interpolated_templates() -> None:
    result = ActionResult(
        ok=True,
        code='wordpress.created',
        message='created post',
        outputs={'post_id': 42, 'permalink': 'https://example.test/post/42'},
    )

    payload = {
        'code': '{{ result.code }}',
        'message': 'status={{ result.message }}',
        'post_id': '{{ result.outputs.post_id }}',
        'link': 'link={{ result.outputs.permalink }}',
    }

    assert render_payload(payload, _event(), result) == {
        'code': 'wordpress.created',
        'message': 'status=created post',
        'post_id': 42,
        'link': 'link=https://example.test/post/42',
    }


def test_render_payload_without_subject_or_result_uses_empty_subject_and_keeps_result_templates() -> None:
    event = _event().model_copy(update={'subject_ref': None})

    assert render_payload('{{ event.subject_ref }}', event) == ''
    assert render_payload('{{ result.code }}', event) == '{{ result.code }}'


def test_render_payload_preserves_exact_none_values() -> None:
    event = _event().model_copy(update={'attrs': {**_event().attrs, 'optional': None}})
    result = ActionResult(ok=True, outputs={'optional': None})

    assert render_payload('{{ event.attrs.optional }}', event) is None
    assert render_payload('{{ result.outputs.optional }}', event, result) is None


def test_render_payload_maps_missing_exact_optional_values_to_none() -> None:
    result = ActionResult(ok=True, outputs={})

    assert render_payload('{{ event.attrs.missing }}', _event()) is None
    assert render_payload('{{ result.outputs.missing }}', _event(), result) is None


def test_render_rule_variables_supports_dependencies_nested_values_and_exact_types() -> None:
    variables = render_rule_variables(
        {
            'chat': '{{ event.attrs.chat }}',
            'chat_id': '{{ vars.chat.id }}',
            'summary': {
                'id': '{{ vars.chat_id }}',
                'text': 'chat={{ vars.chat_id }} {{ event.attrs.text }}',
            },
        },
        _event(),
    )

    assert variables == {
        'chat': {'id': 99, 'type': 'private'},
        'chat_id': 99,
        'summary': {'id': 99, 'text': 'chat=99 hello'},
    }
    assert render_payload('{{ vars.summary }}', _event(), variables=variables) == {
        'id': 99,
        'text': 'chat=99 hello',
    }


def test_render_rule_variables_fails_closed_on_missing_event_values() -> None:
    with pytest.raises(ValueError, match='event.attrs.missing'):
        render_rule_variables({'chat': '{{ event.attrs.missing }}'}, _event())
