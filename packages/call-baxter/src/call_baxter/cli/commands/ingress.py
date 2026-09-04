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
    ingress = add_command(subparsers, "ingress", help="Inspect and invoke ingress adapters.")
    commands = add_subcommands(ingress)

    list_parser = add_command(commands, "list", help="List ingress adapters.")
    set_handler(list_parser, _list)

    runs = add_command(commands, "runs", help="List recorded ingress runs.")
    runs.add_argument("--ingress-name", metavar="NAME")
    runs.add_argument("--limit", type=_bounded_limit, default=100, metavar="N")
    set_handler(runs, _runs)

    run = add_command(
        commands,
        "run",
        help="Invoke an ingress adapter with a JSON payload.",
        description=(
            "Invoke an ingress adapter. Preferred syntax uses positional NAME PAYLOAD_FILE; "
            "the old --name/--payload-file spelling remains accepted."
        ),
    )
    run.add_argument("name", nargs="?", metavar="NAME")
    run.add_argument("payload_file", nargs="?", metavar="PAYLOAD_FILE")
    run.add_argument("--name", dest="_name_option", metavar="NAME", help=argparse.SUPPRESS)
    run.add_argument(
        "--payload-file", dest="_payload_file_option", metavar="PATH", help=argparse.SUPPRESS
    )
    set_handler(run, _run)

    reingest = add_command(commands, "reingest", help="Re-run a recorded ingress payload.")
    reingest.add_argument("ingress_ref", metavar="INGRESS_REF")
    set_handler(reingest, _reingest)


def _bounded_limit(value: str) -> int:
    parsed = int(value)
    if not 1 <= parsed <= 500:
        raise argparse.ArgumentTypeError("must be between 1 and 500")
    return parsed


def _list(ctx: CliContext, _args: argparse.Namespace) -> None:
    ctx.emit({"items": ctx.client().list_ingress()})


def _runs(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit(
        {
            "items": ctx.client().list_ingress_runs(
                ingress_name=args.ingress_name,
                limit=args.limit,
            )
        }
    )


def _run(ctx: CliContext, args: argparse.Namespace) -> None:
    parser: argparse.ArgumentParser = args._handler_parser
    name = resolve_compat_value(args, parser, "name", "_name_option", label="NAME")
    payload_file = resolve_compat_value(
        args, parser, "payload_file", "_payload_file_option", label="PAYLOAD_FILE"
    )
    ctx.emit(ctx.client().run_ingress(name, load_payload_file(payload_file)))


def _reingest(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit(ctx.client().reingest_ingress(args.ingress_ref))
