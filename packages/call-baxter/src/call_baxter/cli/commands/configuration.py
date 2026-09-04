from __future__ import annotations

import argparse
from typing import Any

from ..common import CliContext, add_command, add_subcommands, set_handler


def register(subparsers: Any) -> None:
    config = add_command(
        subparsers,
        "config",
        help="Inspect the active effective configuration.",
        description=(
            "Inspect the active effective configuration. Secret-like values are always redacted."
        ),
    )
    commands = add_subcommands(config)
    show = add_command(commands, "show", help="Print the active redacted configuration.")
    set_handler(show, _show)


def _show(ctx: CliContext, _args: argparse.Namespace) -> None:
    ctx.emit(ctx.client().config())
