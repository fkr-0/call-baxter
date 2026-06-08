from __future__ import annotations

from pathlib import Path

import yaml

from .models import RuleLoadResult, RuleSpec


def load_rules(rule_dir: Path) -> tuple[list[RuleSpec], RuleLoadResult]:
    if not rule_dir.exists():
        return [], RuleLoadResult(count=0, ids=[])
    rules: list[RuleSpec] = []
    for path in sorted(rule_dir.glob('*.yml')) + sorted(rule_dir.glob('*.yaml')):
        payload = yaml.safe_load(path.read_text(encoding='utf-8'))
        if payload is None:
            continue
        rules.append(RuleSpec.model_validate(payload))
    return rules, RuleLoadResult(count=len(rules), ids=[rule.id for rule in rules])
