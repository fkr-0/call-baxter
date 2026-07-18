from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from call_baxter.models import EventEnvelope, MatchSpec, RuleSpec
from call_baxter.rules import load_rules
from call_baxter.runtime_rules import RuleEngine


def test_load_rules_reads_yaml_files_in_stable_order(tmp_path: Path) -> None:
    (tmp_path / 'b.yml').write_text(
        'id: b-rule\nmatch:\n  kind: system.*\nactions:\n  - kind: system.log\n',
        encoding='utf-8',
    )
    (tmp_path / 'a.yaml').write_text(
        'id: a-rule\nmatch:\n  kind: telegram.message.new\nactions:\n  - kind: wordpress.create_post\n',
        encoding='utf-8',
    )

    rules, result = load_rules(tmp_path)

    assert [rule.id for rule in rules] == ['b-rule', 'a-rule']
    assert result.count == 2
    assert result.ids == ['b-rule', 'a-rule']


def test_load_rules_skips_invalid_or_non_mapping_files(tmp_path: Path) -> None:
    (tmp_path / 'valid.yml').write_text('id: valid\nmatch:\n  kind: system.heartbeat\nactions: []\n', encoding='utf-8')
    (tmp_path / 'invalid.yml').write_text('- not-a-mapping\n', encoding='utf-8')
    (tmp_path / 'missing-id.yml').write_text('match:\n  kind: system.heartbeat\n', encoding='utf-8')

    rules, result = load_rules(tmp_path)

    assert [rule.id for rule in rules] == ['valid']
    assert result.count == 1
    assert result.ids == ['valid']


def test_rule_engine_matching_supports_wildcards_attrs_source_and_disabled_rules() -> None:
    sample_event = EventEnvelope(
        source='system',
        kind='system.heartbeat',
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        attrs={'message': 'ok'},
    )
    enabled = RuleSpec(
        id='enabled',
        match=MatchSpec(source='system', kind='system.*', attrs={'message': 'ok'}),
        actions=[],
    )
    disabled = enabled.model_copy(update={'id': 'disabled', 'enabled': False})
    wrong_attr = enabled.model_copy(update={'id': 'wrong-attr', 'match': MatchSpec(kind='system.*', attrs={'message': 'no'})})
    wrong_source = enabled.model_copy(update={'id': 'wrong-source', 'match': MatchSpec(source='other', kind='system.*')})

    assert RuleEngine.matches(enabled, sample_event) is True
    assert RuleEngine.matches(disabled, sample_event) is False
    assert RuleEngine.matches(wrong_attr, sample_event) is False
    assert RuleEngine.matches(wrong_source, sample_event) is False
