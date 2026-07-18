from __future__ import annotations

import sys
from types import ModuleType

import pytest

from call_baxter.config import PluginSpec, RuntimeFileConfig
from call_baxter.plugin_loader import load_plugins
from call_baxter.registry import Registry


def _registering_module(name: str, calls: list[str]) -> ModuleType:
    module = ModuleType(name)

    def register(registry: Registry) -> None:
        calls.append(name)

    module.register = register  # type: ignore[attr-defined]
    sys.modules[name] = module
    return module


def test_load_plugins_orders_configured_plugins_by_explicit_dependencies() -> None:
    calls: list[str] = []
    base = _registering_module('tests.plugin_base', calls)
    feature = _registering_module('tests.plugin_feature', calls)
    extension = _registering_module('tests.plugin_extension', calls)

    registry = Registry()
    loaded = load_plugins(
        registry,
        [
            PluginSpec(module=extension.__name__, depends_on=[feature.__name__]),
            PluginSpec(module=feature.__name__, depends_on=[base.__name__]),
            PluginSpec(module=base.__name__),
        ],
    )

    assert loaded == [base.__name__, feature.__name__, extension.__name__]
    assert calls == loaded


def test_runtime_file_config_preserves_plugin_dependencies(tmp_path) -> None:
    config_path = tmp_path / 'config.yml'
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - module: tests.plugin_feature',
                '    depends_on:',
                '      - tests.plugin_base',
                f'rules_dir: {rules_dir}',
            ]
        ),
        encoding='utf-8',
    )

    [plugin] = RuntimeFileConfig.load(config_path).normalized_plugins()

    assert plugin.depends_on == ['tests.plugin_base']


def test_load_plugins_rejects_unknown_dependencies() -> None:
    registry = Registry()

    with pytest.raises(ValueError, match='unknown plugin dependency'):
        load_plugins(registry, [PluginSpec(module='tests.plugin_feature', depends_on=['tests.plugin_base'])])


def test_load_plugins_rejects_dependency_cycles() -> None:
    registry = Registry()

    with pytest.raises(ValueError, match='plugin dependency cycle'):
        load_plugins(
            registry,
            [
                PluginSpec(module='tests.plugin_a', depends_on=['tests.plugin_b']),
                PluginSpec(module='tests.plugin_b', depends_on=['tests.plugin_a']),
            ],
        )
