from __future__ import annotations

import logging
from pathlib import Path

import yaml

from .models import RuleLoadResult, RuleSpec

logger = logging.getLogger(__name__)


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
