from __future__ import annotations

import argparse
from typing import Any

from ..common import CliContext, add_command, add_subcommands, set_handler


def register(subparsers: Any) -> None:
    health = add_command(subparsers, "health", help="Check daemon/runtime health.")
    set_handler(health, _health)

    reload_parser = add_command(subparsers, "reload", help="Reload the active runtime configuration.")
    set_handler(reload_parser, _reload)

    plugins = add_command(subparsers, "plugins", help="Inspect loaded plugins.")
    plugin_commands = add_subcommands(plugins)
    plugin_list = add_command(plugin_commands, "list", help="List loaded plugin identifiers.")
    plugin_list.add_argument("--kind", help=argparse.SUPPRESS)
    set_handler(plugin_list, _plugins_list)

    rules = add_command(subparsers, "rules", help="Inspect active rules.")
    rule_commands = add_subcommands(rules)
    rule_list = add_command(rule_commands, "list", help="List active rules.")
    rule_list.add_argument("--kind", metavar="KIND", help="Filter by matched event kind.")
    set_handler(rule_list, _rules_list)


def _health(ctx: CliContext, _args: argparse.Namespace) -> int:
    result = ctx.client().health()
    ctx.emit(result)
    return 0 if result.get("ok") is True else 1


def _reload(ctx: CliContext, _args: argparse.Namespace) -> None:
    ctx.emit(ctx.client().reload())


def _plugins_list(ctx: CliContext, args: argparse.Namespace) -> None:
    items = ctx.client().list_plugins()
    # `--kind` existed in the old Pydantic CLI but was never actually applied.
    # Keep it as a compatibility input and make it useful by matching plugin ids.
    if args.kind:
        needle = str(args.kind).casefold()
        items = [item for item in items if needle in item.casefold()]
    ctx.emit({"items": items})


def _rules_list(ctx: CliContext, args: argparse.Namespace) -> None:
    items = ctx.client().list_rules()
    if args.kind:
        kind = str(args.kind)
        items = [item for item in items if _rule_kind(item) == kind]
    ctx.emit({"items": items})


def _rule_kind(rule: dict[str, Any]) -> str | None:
    match = rule.get("match")
    if isinstance(match, dict):
        value = match.get("kind")
        return str(value) if value is not None else None
    value = rule.get("kind")
    return str(value) if value is not None else None
