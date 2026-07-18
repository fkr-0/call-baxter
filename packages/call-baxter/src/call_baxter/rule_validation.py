from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from fnmatch import fnmatch
import re

import yaml
from pydantic import ValidationError

from .models import RuleSpec


def _invalid(errors: list[str]) -> dict[str, Any]:
    return {'ok': False, 'errors': errors, 'rule': None, 'action_kinds': []}


def validate_rule_source(source: str) -> dict[str, Any]:
    try:
        payload = yaml.safe_load(source)
    except yaml.YAMLError as exc:
        return _invalid([str(exc)])
    if payload is None:
        return _invalid(["rule source is empty"])
    if not isinstance(payload, dict):
        return _invalid(["rule source must be a YAML mapping"])
    try:
        rule = RuleSpec.model_validate(payload)
    except ValidationError as exc:
        errors = []
        for error in exc.errors():
            loc = ".".join(str(part) for part in error["loc"])
            errors.append(f"{loc}: {error['msg']}")
        return _invalid(errors)
    dumped = rule.model_dump()
    kinds = [action.kind for action in rule.actions]
    return {"ok": True, "errors": [], "rule": dumped, "action_kinds": kinds}


def dry_run_rule_source(source: str, event: dict[str, Any]) -> dict[str, Any]:
    validation = validate_rule_source(source)
    if not validation["ok"]:
        return {**validation, "matched": False, "actions": []}
    rule = cast(dict[str, Any], validation["rule"])
    match = cast(dict[str, Any], rule["match"])
    raw_attrs = event.get("attrs")
    attrs: dict[str, Any] = raw_attrs if isinstance(raw_attrs, dict) else {}
    raw_required_attrs = match.get("attrs")
    required_attrs: dict[str, Any] = raw_required_attrs if isinstance(raw_required_attrs, dict) else {}
    matched = bool(rule.get("enabled", True))
    matched = matched and fnmatch(str(event.get("kind") or ""), str(match.get("kind") or ""))
    if match.get("source") is not None:
        matched = matched and event.get("source") == match.get("source")
    matched = matched and all(attrs.get(key) == value for key, value in required_attrs.items())
    actions = rule.get("actions", []) if matched else []
    return {
        "ok": True,
        "errors": [],
        "rule": rule,
        "matched": matched,
        "action_kinds": [action.get("kind") for action in actions],
        "actions": actions,
    }

def _draft_id(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip(".-_")
    return normalized or "draft-rule"


def save_rule_draft_source(source: str, drafts_dir: Path, name: str | None = None) -> dict[str, Any]:
    validation = validate_rule_source(source)
    if not validation["ok"]:
        return {**validation, "draft_id": None, "path": None}
    rule = cast(dict[str, Any], validation["rule"])
    draft_id = _draft_id(name or str(rule.get("id") or "draft-rule"))
    drafts_dir.mkdir(parents=True, exist_ok=True)
    target = drafts_dir / f"{draft_id}.yml"
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(source, encoding="utf-8")
    tmp.replace(target)
    return {**validation, "draft_id": draft_id, "path": str(target)}
