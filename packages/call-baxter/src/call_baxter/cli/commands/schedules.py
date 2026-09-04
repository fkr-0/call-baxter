from __future__ import annotations

import argparse
from typing import Any

from ..common import CliContext, add_command, add_subcommands, set_handler


def register(subparsers: Any) -> None:
    schedules = add_command(subparsers, "schedules", help="Inspect and operate schedules.")
    commands = add_subcommands(schedules)

    list_parser = add_command(commands, "list", help="List schedules.")
    set_handler(list_parser, _list)

    sync = add_command(commands, "sync", help="Synchronize configured schedules into runtime state.")
    set_handler(sync, _sync)

    run_due = add_command(commands, "run-due", help="Run schedules that are currently due.")
    set_handler(run_due, _run_due)


def _list(ctx: CliContext, _args: argparse.Namespace) -> None:
    ctx.emit({"items": ctx.client().list_schedules()})


def _sync(ctx: CliContext, _args: argparse.Namespace) -> None:
    ctx.emit({"items": ctx.client().sync_schedules()})


def _run_due(ctx: CliContext, _args: argparse.Namespace) -> None:
    ctx.emit({"items": ctx.client().run_due_schedules()})
