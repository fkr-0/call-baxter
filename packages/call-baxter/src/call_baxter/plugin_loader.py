from __future__ import annotations

import importlib
import inspect
from importlib.metadata import entry_points

from .config import PluginSpec
from .registry import Registry


def load_plugins(
    registry: Registry,
    plugins: list[PluginSpec],
    discover_entry_points: bool = False,
    entry_point_groups: list[str] | None = None,
) -> list[str]:
    loaded: list[str] = []
    for plugin in plugins:
        mod = importlib.import_module(plugin.module)
        register = getattr(mod, 'register', None)
        if callable(register):
            if len(inspect.signature(register).parameters) >= 2:
                register(registry, plugin.config)
            else:
                register(registry)
            loaded.append(plugin.module)
    if discover_entry_points:
        for group in entry_point_groups or ['call_baxter.plugins']:
            for ep in entry_points().select(group=group):
                plugin = ep.load()
                plugin(registry)
                loaded.append(f'{group}:{ep.name}')
    registry.loaded_plugins = loaded
    return loaded
