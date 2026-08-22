from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import yaml

from .models import RuleLoadResult, RuleSpec

logger = logging.getLogger(__name__)


def ordered_rule_specs(rules: list[RuleSpec]) -> list[RuleSpec]:
    """Return the canonical runtime policy order."""
    return sorted(rules, key=lambda rule: (-rule.priority, rule.id))


def rule_set_fingerprint(rules: list[RuleSpec]) -> str:
    """Fingerprint normalized active rule content and runtime order deterministically."""
    normalized = [rule.model_dump(mode='json') for rule in ordered_rule_specs(rules)]
    canonical = json.dumps(
        normalized,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=False,
    ).encode('utf-8')
    return f'sha256:{hashlib.sha256(canonical).hexdigest()}'


def load_rules(
    rule_dir: Path,
    *,
    strict: bool = False,
) -> tuple[list[RuleSpec], RuleLoadResult]:
    if not rule_dir.exists():
        return [], RuleLoadResult(count=0, ids=[])
    rules: list[RuleSpec] = []
    errors: list[str] = []
    seen_ids: set[str] = set()
    for path in sorted(rule_dir.glob('*.yml')) + sorted(rule_dir.glob('*.yaml')):
        try:
            payload = yaml.safe_load(path.read_text(encoding='utf-8'))
        except yaml.YAMLError as exc:
            logger.warning('skipping malformed rule file %s: %s', path, exc)
            errors.append(f'{path.name}: malformed YAML: {exc}')
            continue
        if payload is None:
            continue
        if not isinstance(payload, dict):
            logger.warning('skipping non-mapping rule file %s', path)
            errors.append(f'{path.name}: rule source must be a mapping')
            continue
        try:
            rule = RuleSpec.model_validate(payload)
        except Exception as exc:
            logger.warning('skipping invalid rule file %s: %s', path, exc)
            errors.append(f'{path.name}: invalid rule: {exc}')
            continue
        if rule.id in seen_ids:
            logger.warning('skipping duplicate rule id %s from %s', rule.id, path)
            errors.append(f'{path.name}: duplicate rule id: {rule.id}')
            continue
        seen_ids.add(rule.id)
        rules.append(rule)
    if strict and errors:
        raise ValueError('invalid rule set: ' + '; '.join(errors))
    return rules, RuleLoadResult(count=len(rules), ids=[rule.id for rule in rules])
