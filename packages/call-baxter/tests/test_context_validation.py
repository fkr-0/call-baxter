from __future__ import annotations

from datetime import datetime, timezone

from call_baxter.context import ContextFieldSpec, ContextSpec


def test_context_spec_validates_required_and_optional_field_types() -> None:
    spec = ContextSpec(
        required=[
            ContextFieldSpec(name='title', type='string', description='Title'),
            ContextFieldSpec(name='count', type='integer', description='Count'),
            ContextFieldSpec(name='created_at', type='datetime', description='Creation time'),
        ],
        optional=[
            ContextFieldSpec(name='ratio', type='number', description='Ratio'),
            ContextFieldSpec(name='enabled', type='boolean', description='Flag'),
            ContextFieldSpec(name='metadata', type='object', description='Object payload'),
            ContextFieldSpec(name='items', type='array', description='Array payload'),
        ],
    )

    assert spec.validate_payload(
        {
            'title': 'hello',
            'count': 3,
            'created_at': datetime(2026, 1, 2, tzinfo=timezone.utc),
            'ratio': 1.5,
            'enabled': False,
            'metadata': {'a': 1},
            'items': [1, 2],
        }
    ) == []

    assert spec.validate_payload(
        {
            'title': 'hello',
            'count': 3,
            'created_at': '2026-01-02T00:00:00Z',
            'metadata': None,
        }
    ) == []

    assert spec.validate_payload({'title': 'hello', 'count': True, 'created_at': 'not-a-date'}) == [
        'invalid type for field count: expected integer',
        'invalid type for field created_at: expected datetime',
    ]

    assert spec.validate_payload({'count': 1, 'created_at': '2026-01-02T00:00:00Z'}) == [
        'missing required field: title'
    ]


def test_context_spec_rejects_bool_as_number_and_reports_optional_errors() -> None:
    spec = ContextSpec(
        required=[ContextFieldSpec(name='amount', type='number', description='Amount')],
        optional=[ContextFieldSpec(name='metadata', type='object', description='Object payload')],
    )

    assert spec.validate_payload({'amount': True, 'metadata': []}) == [
        'invalid type for field amount: expected number',
        'invalid type for field metadata: expected object',
    ]


def test_context_spec_accepts_json_object_as_mapping_or_encoded_mapping() -> None:
    spec = ContextSpec(
        required=[ContextFieldSpec(name='markup', type='json_object', description='Markup')]
    )

    assert spec.validate_payload({'markup': {'inline_keyboard': []}}) == []
    assert spec.validate_payload({'markup': '{"inline_keyboard":[]}'}) == []
    assert spec.validate_payload({'markup': '[]'}) == [
        'invalid type for field markup: expected json_object'
    ]
    assert spec.validate_payload({'markup': 'not-json'}) == [
        'invalid type for field markup: expected json_object'
    ]


def test_context_spec_serializes_required_and_optional_field_specs() -> None:
    spec = ContextSpec(
        required=[ContextFieldSpec(name='title', type='string', description='Title')],
        optional=[ContextFieldSpec(name='tags', type='array', description='Tags')],
    )

    assert spec.as_dict() == {
        'required': [{'name': 'title', 'type': 'string', 'description': 'Title'}],
        'optional': [{'name': 'tags', 'type': 'array', 'description': 'Tags'}],
    }
