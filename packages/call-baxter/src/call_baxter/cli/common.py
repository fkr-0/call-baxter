from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from pydantic import ValidationError

from ..client import RuntimeClient, build_client

Handler = Callable[["CliContext", argparse.Namespace], int | None]


@dataclass(slots=True)
class CliContext:
    config_file: str | None
    database_url: str | None
    daemon_url: str | None
    daemon_api_key: str | None
    output: str = "json"
    _client: RuntimeClient | None = field(default=None, init=False, repr=False)

    def client(self) -> RuntimeClient:
        if self._client is None:
            self._client = build_client(
                self.config_file,
                self.database_url,
                self.daemon_url,
                self.daemon_api_key,
            )
        return self._client

    def close(self) -> None:
        client = self._client
        if client is None:
            return
        close = getattr(client, "close", None)
        if callable(close):
            close()
        self._client = None

    def emit(self, value: Any) -> None:
        if self.output == "json":
            print(json.dumps(value, indent=2, sort_keys=True, default=str))
            return
        _emit_text(value)


def _emit_text(value: Any) -> None:
    if isinstance(value, dict) and set(value) == {"items"} and isinstance(value["items"], list):
        for item in value["items"]:
            if isinstance(item, (str, int, float, bool)) or item is None:
                print(item)
            else:
                print(json.dumps(item, sort_keys=True, default=str))
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (str, int, float, bool)) or item is None:
                print(f"{key}: {item}")
            else:
                print(f"{key}: {json.dumps(item, sort_keys=True, default=str)}")
        return
    if isinstance(value, list):
        for item in value:
            print(item if isinstance(item, str) else json.dumps(item, sort_keys=True, default=str))
        return
    print(value)


def add_command(
    subparsers: Any,
    name: str,
    *,
    help: str,
    description: str | None = None,
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(name, help=help, description=description or help)
    set_help_handler(parser)
    return parser


def add_subcommands(parser: argparse.ArgumentParser, *, metavar: str = "COMMAND") -> Any:
    return parser.add_subparsers(dest=f"_{parser.prog.replace(' ', '_')}_command", metavar=metavar)


def set_handler(parser: argparse.ArgumentParser, handler: Handler) -> None:
    parser.set_defaults(_handler=handler, _handler_parser=parser)


def set_help_handler(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(_handler=_show_help, _handler_parser=parser)


def _show_help(_ctx: CliContext, args: argparse.Namespace) -> int:
    args._handler_parser.print_help()
    return 0


def resolve_compat_value(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    positional: str,
    compatibility_option: str,
    *,
    label: str,
) -> str:
    positional_value = getattr(args, positional, None)
    option_value = getattr(args, compatibility_option, None)
    if positional_value is not None and option_value is not None and positional_value != option_value:
        parser.error(f"conflicting values for {label}: {positional_value!r} and {option_value!r}")
    value = positional_value if positional_value is not None else option_value
    if value is None:
        parser.error(f"missing required argument: {label}")
    return str(value)


def context_from_namespace(args: argparse.Namespace) -> CliContext:
    return CliContext(
        config_file=args.config_file,
        database_url=args.database_url,
        daemon_url=args.daemon_url,
        daemon_api_key=args.daemon_api_key,
        output=args.output,
    )


def env_default(name: str) -> str | None:
    value = os.getenv(name)
    return value if value not in {None, ""} else None


def run_handler(ctx: CliContext, args: argparse.Namespace) -> int:
    handler: Handler = args._handler
    try:
        result = handler(ctx, args)
        return 0 if result is None else int(result)
    except Exception as exc:
        # The operator CLI is a process boundary: configuration, transport, plugin,
        # and payload failures should be concise diagnostics rather than Python or
        # Pydantic tracebacks. argparse/SystemExit and Ctrl-C are intentionally not
        # caught because they derive from BaseException instead.
        print(f"cb: error: {_friendly_error(exc)}", file=sys.stderr)
        return 2
    finally:
        ctx.close()


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts: list[str] = []
        for item in exc.errors(include_url=False):
            location = ".".join(str(piece) for piece in item.get("loc", ())) or "configuration"
            parts.append(f"{location}: {item.get('msg', 'invalid value')}")
        return "; ".join(parts) or "invalid configuration"
    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        return f"HTTP {response.status_code} for {response.request.method} {response.request.url}"
    return str(exc)
