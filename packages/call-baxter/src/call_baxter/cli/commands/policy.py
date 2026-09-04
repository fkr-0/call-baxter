from __future__ import annotations

import argparse
from typing import Any

from ..common import CliContext, add_command, add_subcommands, set_handler


def register(subparsers: Any) -> None:
    policy = add_command(
        subparsers,
        "policy",
        help="Inspect and replay policy evidence without executing actions.",
    )
    commands = add_subcommands(policy)

    outcomes = add_command(commands, "outcomes", help="List persisted policy outcomes.")
    outcomes.add_argument("--event-ref")
    outcomes.add_argument("--rule-id")
    outcomes.add_argument("--outcome")
    outcomes.add_argument("--limit", type=_bounded_limit, default=100, metavar="N")
    set_handler(outcomes, _outcomes)

    simulate = add_command(commands, "simulate", help="Simulate a persisted event under current policy.")
    simulate.add_argument("event_ref", metavar="EVENT_REF")
    set_handler(simulate, _simulate)

    replay = add_command(commands, "replay", help="Replay durable historical policy evidence.")
    replay.add_argument("event_ref", metavar="EVENT_REF")
    set_handler(replay, _replay)

    eligibility = add_command(
        commands,
        "replay-eligibility",
        help="Explain replay-safety prerequisites for recorded selected action chains.",
    )
    eligibility.add_argument("event_ref", metavar="EVENT_REF")
    eligibility.add_argument("--limit", type=_bounded_limit, default=100, metavar="N")
    set_handler(eligibility, _eligibility)


def _bounded_limit(value: str) -> int:
    parsed = int(value)
    if not 1 <= parsed <= 500:
        raise argparse.ArgumentTypeError("must be between 1 and 500")
    return parsed


def _outcomes(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit(
        ctx.client().list_policy_outcomes(
            event_ref=args.event_ref,
            rule_id=args.rule_id,
            outcome=args.outcome,
            limit=args.limit,
        )
    )


def _simulate(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit(ctx.client().simulate_policy(args.event_ref))


def _replay(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit(ctx.client().replay_policy(args.event_ref))


def _eligibility(ctx: CliContext, args: argparse.Namespace) -> None:
    ctx.emit(ctx.client().action_replay_eligibility(args.event_ref, limit=args.limit))
