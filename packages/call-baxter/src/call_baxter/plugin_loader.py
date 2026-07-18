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
    """Import and register configured plugins plus optional entry points."""
    loaded: list[str] = []
    for plugin in _ordered_plugins(plugins):
        try:
            mod = importlib.import_module(plugin.module)
        except (ModuleNotFoundError, ImportError) as exc:
            raise ImportError(f'failed to import plugin {plugin.module!r}: {exc}') from exc
        register = getattr(mod, 'register', None)
        if not callable(register):
            raise ValueError(f'configured plugin {plugin.module!r} has no callable register()')
        params = inspect.signature(register).parameters
        if len(params) >= 2:
            register(registry, plugin.config)
        else:
            register(registry)
        loaded.append(plugin.module)
    if discover_entry_points:
        for group in entry_point_groups or ['call_baxter.plugins']:
            for ep in entry_points().select(group=group):
                plugin = ep.load()
                if not callable(plugin):
                    raise ValueError(
                        f'plugin entry point {group}:{ep.name} did not load a callable'
                    )
                plugin(registry)
                loaded.append(f'{group}:{ep.name}')
    registry.loaded_plugins = loaded
    return loaded


def _ordered_plugins(plugins: list[PluginSpec]) -> list[PluginSpec]:
    by_module: dict[str, PluginSpec] = {}
    for plugin in plugins:
        if plugin.module in by_module:
            raise ValueError(f'duplicate plugin module configured: {plugin.module}')
        by_module[plugin.module] = plugin

    for plugin in plugins:
        for dependency in plugin.depends_on:
            if dependency not in by_module:
                raise ValueError(f'unknown plugin dependency {dependency!r} required by {plugin.module!r}')

    ordered: list[PluginSpec] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(module: str, stack: tuple[str, ...]) -> None:
        if module in visited:
            return
        if module in visiting:
            cycle = ' -> '.join((*stack, module))
            raise ValueError(f'plugin dependency cycle detected: {cycle}')
        visiting.add(module)
        plugin = by_module[module]
        for dependency in plugin.depends_on:
            visit(dependency, (*stack, module))
        visiting.remove(module)
        visited.add(module)
        ordered.append(plugin)

    for plugin in plugins:
        visit(plugin.module, ())
    return ordered
