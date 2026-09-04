from __future__ import annotations

import argparse
from typing import Any

from ..common import CliContext, add_command, add_subcommands, set_handler


def register(top_level_subparsers: Any, events_subparsers: Any) -> None:
    telegram = add_command(
        top_level_subparsers,
        "telegram",
        help="Telegram plugin operator helpers.",
        description=(
            "Telegram-specific operator helpers. Generic Telegram actions, ingress, and pollers "
            "remain available through the generic actions/ingress/pollers commands."
        ),
    )
    commands = add_subcommands(telegram)
    reingest = add_command(
        commands,
        "reingest",
        help="Re-run telegram.update from a stored Telegram event's raw update.",
    )
    reingest.add_argument("event_ref", metavar="EVENT_REF")
    set_handler(reingest, _reingest)

    # Compatibility surface from <=0.7.7. Implementation stays in the Telegram
    # CLI extension rather than leaking Telegram knowledge back into core events.
    compatibility = add_command(
        events_subparsers,
        "reingest-telegram",
        help="Compatibility alias for 'telegram reingest'.",
    )
    compatibility.add_argument("event_ref", metavar="EVENT_REF")
    set_handler(compatibility, _reingest)


def _reingest(ctx: CliContext, args: argparse.Namespace) -> None:
    raw_update = _stored_raw_update(ctx, args.event_ref)
    ctx.emit(ctx.client().run_ingress("telegram.update", raw_update))


def _stored_raw_update(ctx: CliContext, event_ref: str) -> dict[str, Any]:
    for event in ctx.client().list_events():
        if event.get("ref") != event_ref:
            continue
        attrs = event.get("attrs") or {}
        raw_update = attrs.get("raw_update") if isinstance(attrs, dict) else None
        if not isinstance(raw_update, dict):
            raise ValueError(f"{event_ref} does not contain attrs.raw_update")
        return raw_update
    raise ValueError(f"event not found: {event_ref}")
