from __future__ import annotations

import logging
from pathlib import Path

import yaml

from .models import RuleLoadResult, RuleSpec

logger = logging.getLogger(__name__)


def load_rules(rule_dir: Path) -> tuple[list[RuleSpec], RuleLoadResult]:
    if not rule_dir.exists():
        return [], RuleLoadResult(count=0, ids=[])
    rules: list[RuleSpec] = []
    for path in sorted(rule_dir.glob('*.yml')) + sorted(rule_dir.glob('*.yaml')):
        try:
            payload = yaml.safe_load(path.read_text(encoding='utf-8'))
        except yaml.YAMLError as exc:
            logger.warning('skipping malformed rule file %s: %s', path, exc)
            continue
        if payload is None:
            continue
        if not isinstance(payload, dict):
            logger.warning('skipping non-mapping rule file %s', path)
            continue
        try:
            rules.append(RuleSpec.model_validate(payload))
        except Exception as exc:
            logger.warning('skipping invalid rule file %s: %s', path, exc)
    return rules, RuleLoadResult(count=len(rules), ids=[rule.id for rule in rules])
