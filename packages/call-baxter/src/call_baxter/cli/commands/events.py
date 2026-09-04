from __future__ import annotations

import argparse
from datetime import datetime, timezone
from typing import Any

from ...client import load_payload_file
from ...models import EventEnvelope
from ..common import (
    CliContext,
    add_command,
    add_subcommands,
    resolve_compat_value,
    set_handler,
)


def register(subparsers: Any) -> Any:
    events = add_command(subparsers, "events", help="List and publish events.")
    commands = add_subcommands(events)

    list_parser = add_command(commands, "list", help="List recent events.")
    list_parser.add_argument("--kind", metavar="KIND", help="Filter by event kind.")
    set_handler(list_parser, _list)

    publish = add_command(
        commands,
        "publish",
        help="Publish an event from a JSON attributes file.",
        description=(
            "Publish an event. Preferred syntax uses positional KIND SOURCE ATTRS_FILE; "
            "the old --kind/--source/--attrs-file spelling remains accepted."
        ),
    )
    publish.add_argument("kind", nargs="?", metavar="KIND")
    publish.add_argument("source", nargs="?", metavar="SOURCE")
    publish.add_argument("attrs_file", nargs="?", metavar="ATTRS_FILE")
    publish.add_argument("--kind", dest="_kind_option", metavar="KIND", help=argparse.SUPPRESS)
    publish.add_argument("--source", dest="_source_option", metavar="SOURCE", help=argparse.SUPPRESS)
    publish.add_argument(
        "--attrs-file", dest="_attrs_file_option", metavar="PATH", help=argparse.SUPPRESS
    )
    publish.add_argument("--subject-ref", metavar="REF")
    publish.add_argument("--occurred-at", metavar="ISO_TIMESTAMP")
    publish.add_argument(
        "--cancel-propagation",
        action="store_true",
        help="Cancel further rule processing for this event.",
    )
    set_handler(publish, _publish)
    return commands


def _list(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit({"items": ctx.client().list_events(args.kind)})


def _publish(ctx: CliContext, args: argparse.Namespace) -> None:
    parser: argparse.ArgumentParser = args._handler_parser
    kind = resolve_compat_value(args, parser, "kind", "_kind_option", label="KIND")
    source = resolve_compat_value(args, parser, "source", "_source_option", label="SOURCE")
    attrs_file = resolve_compat_value(
        args, parser, "attrs_file", "_attrs_file_option", label="ATTRS_FILE"
    )
    occurred_at = datetime.fromisoformat(args.occurred_at) if args.occurred_at else datetime.now(timezone.utc)
    event = EventEnvelope(
        source=source,
        kind=kind,
        subject_ref=args.subject_ref,
        occurred_at=occurred_at,
        attrs=load_payload_file(attrs_file),
        cancel_propagation=args.cancel_propagation,
    )
    ctx.emit(ctx.client().publish_event(event))
