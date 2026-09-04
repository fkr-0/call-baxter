from __future__ import annotations

import argparse
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

import dotenv

from .commands import actions, configuration, contexts, core, events, ingress, policy, pollers, schedules
from .common import add_subcommands, context_from_namespace, env_default, run_handler, set_help_handler
from .plugins import telegram


def _program_name() -> str:
    candidate = Path(sys.argv[0]).name
    return candidate if candidate in {"cb", "call-baxter"} else "cb"


def build_parser(*, prog: str | None = None) -> argparse.ArgumentParser:
    dotenv.load_dotenv()
    parser = argparse.ArgumentParser(
        prog=prog or _program_name(),
        description=(
            "Call Baxter operator CLI. Global connection options come before the command; "
            "run any command group without a subcommand to see its help."
        ),
        epilog=(
            "Local mode needs --config-file (or CB_CONFIG_FILE). Remote daemon mode only needs "
            "--daemon-url. YAML string values support ${VAR} and ${VAR:-default} expansion."
        ),
    )
    parser.add_argument(
        "--config-file",
        metavar="PATH",
        default=env_default("CB_CONFIG_FILE"),
        help="Runtime YAML config for local mode; defaults to CB_CONFIG_FILE.",
    )
    parser.add_argument(
        "--database-url",
        metavar="URL_OR_PATH",
        default=env_default("CB_DATABASE_URL"),
        help="Local database override; defaults to CB_DATABASE_URL.",
    )
    parser.add_argument(
        "--daemon-url",
        metavar="URL",
        default=env_default("CB_DAEMON_URL"),
        help="Daemon URL (http://host:port or http+unix:///path); defaults to CB_DAEMON_URL.",
    )
    parser.add_argument(
        "--daemon-api-key",
        metavar="TOKEN",
        default=env_default("CALL_BAXTER_API_KEY"),
        help="Daemon admin bearer token; defaults to CALL_BAXTER_API_KEY.",
    )
    parser.add_argument(
        "--output",
        choices=("json", "text"),
        default="json",
        help="Output format (default: json).",
    )
    set_help_handler(parser)

    command_parsers = add_subcommands(parser)
    core.register(command_parsers)
    configuration.register(command_parsers)
    policy.register(command_parsers)
    contexts.register(command_parsers)
    event_parsers = events.register(command_parsers)
    actions.register(command_parsers)
    ingress.register(command_parsers)
    pollers.register(command_parsers)
    schedules.register(command_parsers)

    # Plugin-specific operator flows stay behind their plugin boundary. Telegram
    # owns both its clean top-level namespace and its old events alias.
    telegram.register(command_parsers, event_parsers)
    return parser


def _run(argv: list[str], *, prog: str) -> int:
    parser = build_parser(prog=prog)
    if not argv:
        parser.print_help()
        return 0
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code in {None, 0}:
            return 0
        raise
    ctx = context_from_namespace(args)
    return run_handler(ctx, args)


def main(argv: list[str] | None = None) -> None:
    code = _run(list(sys.argv[1:] if argv is None else argv), prog=_program_name())
    if code:
        raise SystemExit(code)


def run_cli(argv: list[str]) -> str:
    """Run the CLI in-process for tests and return standard output."""
    output = io.StringIO()
    with redirect_stdout(output):
        code = _run(list(argv), prog="cb")
    if code:
        raise SystemExit(code)
    return output.getvalue()


if __name__ == "__main__":
    main()
