from __future__ import annotations

import argparse
from typing import Any

from ...client import load_payload_file
from ..common import (
    CliContext,
    add_command,
    add_subcommands,
    resolve_compat_value,
    set_handler,
)


def register(subparsers: Any) -> None:
    pollers = add_command(subparsers, "pollers", help="Inspect and manually run pollers.")
    commands = add_subcommands(pollers)

    list_parser = add_command(commands, "list", help="List pollers.")
    set_handler(list_parser, _list)

    run = add_command(
        commands,
        "run",
        help="Run a poller with optional JSON configuration.",
        description=(
            "Run a poller. Preferred syntax uses positional NAME [CONFIG_FILE]; "
            "the old --name/--config-file spelling remains accepted."
        ),
    )
    run.add_argument("name", nargs="?", metavar="NAME")
    run.add_argument("config_file", nargs="?", metavar="CONFIG_FILE")
    run.add_argument("--name", dest="_name_option", metavar="NAME", help=argparse.SUPPRESS)
    run.add_argument(
        "--config-file", dest="_config_file_option", metavar="PATH", help=argparse.SUPPRESS
    )
    set_handler(run, _run)


def _list(ctx: CliContext, _args: argparse.Namespace) -> None:
    ctx.emit({"items": ctx.client().list_pollers()})


def _run(ctx: CliContext, args: argparse.Namespace) -> None:
    parser: argparse.ArgumentParser = args._handler_parser
    name = resolve_compat_value(args, parser, "name", "_name_option", label="NAME")
    config_file = args.config_file
    option_file = args._config_file_option
    if config_file is not None and option_file is not None and config_file != option_file:
        parser.error(f"conflicting values for CONFIG_FILE: {config_file!r} and {option_file!r}")
    config_path = config_file if config_file is not None else option_file
    config = load_payload_file(config_path) if config_path else {}
    ctx.emit(ctx.client().run_poller(name, config))
