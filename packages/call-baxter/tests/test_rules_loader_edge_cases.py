from __future__ import annotations

from pathlib import Path

import pytest

from call_baxter.rules import load_rules


def test_load_rules_returns_empty_result_for_missing_directory(tmp_path: Path) -> None:
    rules, result = load_rules(tmp_path / 'missing-rules')

    assert rules == []
    assert result.count == 0
    assert result.ids == []


def test_load_rules_skips_empty_non_mapping_malformed_and_invalid_files(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / 'empty.yml').write_text('', encoding='utf-8')
    (rules_dir / 'list.yml').write_text('- not\n- a\n- mapping\n', encoding='utf-8')
    (rules_dir / 'malformed.yml').write_text('id: [unterminated\n', encoding='utf-8')
    (rules_dir / 'invalid.yml').write_text('id: broken\n', encoding='utf-8')
    (rules_dir / 'valid.yaml').write_text(
        '\n'.join(
            [
                'id: valid-rule',
                'match:',
                '  kind: system.heartbeat',
                'actions:',
                '  - kind: system.log',
            ]
        ),
        encoding='utf-8',
    )

    rules, result = load_rules(rules_dir)

    assert [rule.id for rule in rules] == ['valid-rule']
    assert result.count == 1
    assert result.ids == ['valid-rule']


def test_load_rules_strict_rejects_invalid_and_duplicate_rules(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    valid_source = (
        'id: duplicate\n'
        'match:\n'
        '  kind: system.heartbeat\n'
        'actions: []\n'
    )
    (rules_dir / '01-valid.yml').write_text(valid_source, encoding='utf-8')
    (rules_dir / '02-duplicate.yml').write_text(valid_source, encoding='utf-8')
    (rules_dir / '03-invalid.yml').write_text('id: invalid\n', encoding='utf-8')

    with pytest.raises(ValueError, match='duplicate rule id.*invalid rule'):
        load_rules(rules_dir, strict=True)
