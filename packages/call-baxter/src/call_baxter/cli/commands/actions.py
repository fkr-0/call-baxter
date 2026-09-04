from __future__ import annotations

import argparse
from typing import Any

from ...client import load_payload_file
from ...models import ActionInvocation
from ..common import (
    CliContext,
    add_command,
    add_subcommands,
    resolve_compat_value,
    set_handler,
)


def register(subparsers: Any) -> None:
    actions = add_command(subparsers, "actions", help="Inspect and execute actions.")
    commands = add_subcommands(actions)

    list_parser = add_command(commands, "list", help="List available actions.")
    list_parser.add_argument("--kind", metavar="KIND", help="Filter by action kind.")
    set_handler(list_parser, _list)

    execute = add_command(
        commands,
        "execute",
        help="Execute an action from a JSON arguments file.",
        description=(
            "Execute an action. Preferred syntax uses positional KIND ARGS_FILE; "
            "the old --kind/--args-file spelling remains accepted."
        ),
    )
    execute.add_argument("kind", nargs="?", metavar="KIND")
    execute.add_argument("args_file", nargs="?", metavar="ARGS_FILE")
    execute.add_argument("--kind", dest="_kind_option", metavar="KIND", help=argparse.SUPPRESS)
    execute.add_argument(
        "--args-file", dest="_args_file_option", metavar="PATH", help=argparse.SUPPRESS
    )
    execute.add_argument("--subject-ref", metavar="REF")
    set_handler(execute, _execute)


def _list(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit({"items": ctx.client().list_actions(args.kind)})


def _execute(ctx: CliContext, args: argparse.Namespace) -> None:
    parser: argparse.ArgumentParser = args._handler_parser
    kind = resolve_compat_value(args, parser, "kind", "_kind_option", label="KIND")
    args_file = resolve_compat_value(
        args, parser, "args_file", "_args_file_option", label="ARGS_FILE"
    )
    invocation = ActionInvocation(
        kind=kind,
        subject_ref=args.subject_ref,
        args=load_payload_file(args_file),
    )
    ctx.emit(ctx.client().execute_action(invocation))
