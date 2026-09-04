from __future__ import annotations

import argparse
from typing import Any, Literal

from ..common import CliContext, add_command, add_subcommands, set_handler

ContextSide = Literal["event", "action"]


def register(subparsers: Any) -> None:
    context = add_command(subparsers, "context", help="Inspect event and action context contracts.")
    sides = add_subcommands(context, metavar="SIDE")
    _register_side(sides, "event")
    _register_side(sides, "action")


def _register_side(subparsers: Any, side: ContextSide) -> None:
    parser = add_command(subparsers, side, help=f"Inspect {side} context contracts.")
    commands = add_subcommands(parser)
    list_parser = add_command(commands, "list", help=f"List {side} context contracts.")
    list_parser.set_defaults(_context_side=side)
    set_handler(list_parser, _list)
    show_parser = add_command(commands, "show", help=f"Show one {side} context contract.")
    show_parser.add_argument("kind", metavar="KIND")
    show_parser.set_defaults(_context_side=side)
    set_handler(show_parser, _show)


def _list(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit(_query(ctx, args._context_side, None))


def _show(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit(_query(ctx, args._context_side, args.kind))


def _query(ctx: CliContext, side: ContextSide, kind: str | None) -> Any:
    client = ctx.client()
    return client.event_context(kind) if side == "event" else client.action_context(kind)
