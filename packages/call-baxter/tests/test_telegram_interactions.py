from __future__ import annotations

import json

import pytest

from call_baxter.telegram_interactions import (
    build_callback_data,
    build_confirmation_request,
    build_decision_request,
    parse_callback_data,
    render_progress_message,
)


def test_decision_builder_is_deterministic_and_round_trippable() -> None:
    interaction = build_decision_request(
        text='Choose deployment mode',
        correlation_id='deploy-42',
        source='agent.build',
        options=[
            {'label': 'Canary', 'action': 'canary'},
            {'label': 'Full', 'action': 'full'},
        ],
        timeout_seconds=900,
        default_action='canary',
    )

    assert interaction.metadata == {
        'kind': 'decision',
        'correlation_id': 'deploy-42',
        'source': 'agent.build',
        'timeout_seconds': 900,
        'default_action': 'canary',
        'actions': ['canary', 'full'],
    }
    assert json.loads(interaction.reply_markup) == {
        'inline_keyboard': [
            [{'text': 'Canary', 'callback_data': 'cbx1|d|deploy-42|canary|agent.build'}],
            [{'text': 'Full', 'callback_data': 'cbx1|d|deploy-42|full|agent.build'}],
        ]
    }
    parsed = parse_callback_data('cbx1|d|deploy-42|full|agent.build')
    assert parsed.kind == 'decision'
    assert parsed.correlation_id == 'deploy-42'
    assert parsed.action == 'full'
    assert parsed.source == 'agent.build'


def test_confirmation_builder_has_explicit_auditable_approve_reject_shape() -> None:
    interaction = build_confirmation_request(
        text='Publish release?',
        correlation_id='release-074',
        source='agent.release',
        timeout_seconds=300,
        default_action='reject',
    )

    markup = json.loads(interaction.reply_markup)
    assert markup['inline_keyboard'][0] == [
        {
            'text': 'Approve',
            'callback_data': 'cbx1|c|release-074|approve|agent.release',
        },
        {
            'text': 'Reject',
            'callback_data': 'cbx1|c|release-074|reject|agent.release',
        },
    ]
    assert interaction.metadata['actions'] == ['approve', 'reject']
    assert interaction.metadata['default_action'] == 'reject'


def test_decision_builder_rejects_duplicate_actions_and_invalid_defaults() -> None:
    with pytest.raises(ValueError, match='duplicate decision action'):
        build_decision_request(
            text='Choose',
            correlation_id='decision-1',
            source='agent',
            options=[
                {'label': 'One', 'action': 'same'},
                {'label': 'Two', 'action': 'same'},
            ],
        )

    with pytest.raises(ValueError, match='default_action'):
        build_decision_request(
            text='Choose',
            correlation_id='decision-1',
            source='agent',
            options=[{'label': 'One', 'action': 'one'}],
            default_action='missing',
        )


def test_callback_builder_rejects_oversized_or_unsafe_payloads() -> None:
    with pytest.raises(ValueError, match='at most 64'):
        build_callback_data(
            kind='decision',
            correlation_id='c' * 40,
            action='a' * 12,
            source='s' * 12,
        )

    with pytest.raises(ValueError, match='ASCII letters'):
        build_callback_data(
            kind='decision',
            correlation_id='contains|separator',
            action='ok',
            source='agent',
        )


def test_progress_renderer_is_compact_and_validates_phase_state() -> None:
    assert render_progress_message(
        title='Release',
        phases=['Build', 'Test', 'Publish'],
        current_phase=2,
        status='running',
        detail='CI is green',
    ) == 'Release [2/3] running\n✓ Build · ▶ Test · ○ Publish\nCI is green'

    assert render_progress_message(
        title='Release',
        phases=['Build', 'Test', 'Publish'],
        current_phase=3,
        status='complete',
    ) == 'Release [3/3] complete\n✓ Build · ✓ Test · ✓ Publish'

    with pytest.raises(ValueError, match='final phase'):
        render_progress_message(
            title='Release',
            phases=['Build', 'Test'],
            current_phase=1,
            status='complete',
        )
