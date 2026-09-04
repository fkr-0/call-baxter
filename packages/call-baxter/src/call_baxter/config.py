from __future__ import annotations

from pathlib import Path
from typing import Any
import os
import re

import yaml
from pydantic import BaseModel, Field

from .models import ScheduleSpec


class PluginSpec(BaseModel):
    module: str = Field(min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)


class RetentionSpec(BaseModel):
    enabled: bool = False
    events_days: int | None = Field(default=None, ge=0)
    actions_days: int | None = Field(default=None, ge=0)
    cleanup_interval_seconds: int = Field(default=86_400, gt=0)


class RuntimeFileConfig(BaseModel):
    config_path: str | None = Field(default=None, exclude=True, repr=False)
    plugins: list[str | PluginSpec] = Field(default_factory=list)
    plugin_config: dict[str, dict[str, Any]] = Field(default_factory=dict)
    rules_dir: str = 'rules.d'
    schedules: list[ScheduleSpec] = Field(default_factory=list)
    retention: RetentionSpec = Field(default_factory=RetentionSpec)
    discover_entry_points: bool = False
    entry_point_groups: list[str] = Field(default_factory=lambda: ['call_baxter.plugins'])

    @classmethod
    def load(cls, path: str | Path) -> 'RuntimeFileConfig':
        path = Path(path)
        payload: dict[str, Any] = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        payload = _expand_env(payload)
        cfg = cls.model_validate(payload)
        rules_dir = Path(cfg.rules_dir)
        if not rules_dir.is_absolute():
            rules_dir = (path.parent / rules_dir).resolve()
        return cfg.model_copy(
            update={
                'config_path': str(path.resolve()),
                'rules_dir': str(rules_dir),
            }
        )

    def normalized_plugins(self) -> list[PluginSpec]:
        specs: list[PluginSpec] = []
        for item in self.plugins:
            if isinstance(item, str):
                specs.append(PluginSpec(module=item, config=self.plugin_config.get(item, {})))
            else:
                merged = {**self.plugin_config.get(item.module, {}), **item.config}
                specs.append(PluginSpec(module=item.module, config=merged, depends_on=list(item.depends_on)))
        return specs

_ENV_PATTERN = re.compile(r'\$\{([^}:]+)(?::-([^}]*))?\}')
_SENSITIVE_CONFIG_KEY_PARTS = (
    'password',
    'passwd',
    'secret',
    'token',
    'api_key',
    'apikey',
    'authorization',
    'credential',
    'private_key',
)


def operator_config_view(config: RuntimeFileConfig) -> dict[str, Any]:
    """Return the effective runtime config with secret-like values redacted."""
    return {
        'config_path': config.config_path,
        'redacted': True,
        'config': _redact_config(config.model_dump(mode='json')),
    }


def _redact_config(value: Any, *, key: str | None = None) -> Any:
    if key is not None:
        normalized = key.casefold().replace('-', '_')
        if any(part in normalized for part in _SENSITIVE_CONFIG_KEY_PARTS):
            return '<redacted>'
    if isinstance(value, dict):
        return {str(item_key): _redact_config(item, key=str(item_key)) for item_key, item in value.items()}
    if isinstance(value, list):
        return [_redact_config(item) for item in value]
    return value


def _expand_env(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _expand_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    if isinstance(value, str):
        def repl(match: re.Match[str]) -> str:
            name = match.group(1)
            default = match.group(2)
            configured = os.environ.get(name)
            if default is not None and not configured:
                return default
            return configured or ''

        return _ENV_PATTERN.sub(repl, value)
    return value
