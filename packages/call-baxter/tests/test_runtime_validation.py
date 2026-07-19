from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from call_baxter.runtime_validation import validate_payload


def test_validate_payload_delegates_to_context_implementation() -> None:
    class Context:
        def validate_payload(self, payload):
            assert payload == {'value': 1}
            return ['custom error']

    assert validate_payload(Context(), {'value': 1}) == ['custom error']


def test_validate_payload_ignores_invalid_delegate_return_shape() -> None:
    class Context:
        def validate_payload(self, payload):
            return ('not', 'a', 'list')

    assert validate_payload(Context(), {}) == []


def test_compatibility_fields_validate_required_optional_and_none() -> None:
    spec = SimpleNamespace(
        required=[
            {'name': 'title', 'type': 'string'},
            SimpleNamespace(name='count', type='integer'),
        ],
        optional=[
            {'name': 'metadata', 'type': 'object'},
            SimpleNamespace(name='enabled', type='boolean'),
        ],
    )

    assert validate_payload(
        spec,
        {'title': 'ok', 'count': 2, 'metadata': None, 'enabled': False},
    ) == []
    assert validate_payload(spec, {'count': True, 'metadata': []}) == [
        'missing required field: title',
        'invalid type for field count: expected integer',
        'invalid type for field metadata: expected object',
    ]


def test_compatibility_datetime_matches_native_iso_validation() -> None:
    spec = SimpleNamespace(
        required=[{'name': 'occurred_at', 'type': 'datetime'}],
        optional=[],
    )

    assert validate_payload(spec, {'occurred_at': '2026-07-19T12:00:00Z'}) == []
    assert validate_payload(
        spec,
        {'occurred_at': datetime(2026, 7, 19, 12, tzinfo=timezone.utc)},
    ) == []
    assert validate_payload(spec, {'occurred_at': 'not-a-timestamp'}) == [
        'invalid type for field occurred_at: expected datetime'
    ]


def test_compatibility_unknown_field_type_remains_forward_compatible() -> None:
    spec = SimpleNamespace(
        required=[{'name': 'future', 'type': 'future-type'}],
        optional=[],
    )

    assert validate_payload(spec, {'future': object()}) == []
