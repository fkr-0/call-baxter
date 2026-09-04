from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

import httpx

from .wordpress_client import WordPressClient


def _bounded_int(value: str, *, minimum: int, maximum: int, name: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{name} must be an integer") from exc
    if not minimum <= parsed <= maximum:
        raise argparse.ArgumentTypeError(f"{name} must be between {minimum} and {maximum}")
    return parsed


def _per_page(value: str) -> int:
    return _bounded_int(value, minimum=1, maximum=100, name="--per-page")


def _max_batches(value: str) -> int:
    return _bounded_int(value, minimum=1, maximum=10000, name="--max-batches")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cb-wp",
        description="Small operator helper for the Call Baxter WordPress REST credentials.",
    )
    parser.add_argument("--base-url", default=os.getenv("WP_BASE_URL"))
    parser.add_argument("--username", default=os.getenv("WP_USERNAME"))
    parser.add_argument(
        "--app-password",
        default=os.getenv("WP_APP_PASSWORD"),
        help="WordPress application password; prefer WP_APP_PASSWORD to avoid shell history.",
    )

    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify", help="Verify the configured application password via users/me.")

    categories = commands.add_parser(
        "categories",
        help="Enumerate WordPress categories as '<int> : <string>'.",
    )
    categories.add_argument("--per-page", type=_per_page, default=100)
    categories.add_argument(
        "--max-batches",
        type=_max_batches,
        default=100,
        help="Fail closed instead of issuing more than this many category requests.",
    )
    return parser


def _client_from_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> WordPressClient:
    missing = [
        name
        for name, value in (
            ("WP_BASE_URL/--base-url", args.base_url),
            ("WP_USERNAME/--username", args.username),
            ("WP_APP_PASSWORD/--app-password", args.app_password),
        )
        if not value
    ]
    if missing:
        parser.error("missing WordPress credentials: " + ", ".join(missing))
    return WordPressClient(
        base_url=str(args.base_url),
        username=str(args.username),
        app_password=str(args.app_password),
    )


def _verify(client: WordPressClient) -> int:
    user = client.get_current_user()
    user_id = user.get("id")
    display_name = user.get("name") or user.get("slug") or user.get("username") or "<unknown>"
    if not isinstance(user_id, int):
        raise ValueError("WordPress users/me response did not contain an integer id")
    print(f"OK {user_id} : {display_name}")
    return 0


def _categories(client: WordPressClient, *, per_page: int, max_batches: int) -> int:
    offset = 0
    for _batch in range(max_batches):
        terms = client.list_categories(offset=offset, per_page=per_page)
        for term in terms:
            print(f"{term.id} : {term.name}")
        if len(terms) < per_page:
            return 0
        offset += len(terms)
    raise RuntimeError(
        f"category enumeration exceeded --max-batches={max_batches}; refusing silent truncation"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    client = _client_from_args(args, parser)
    try:
        if args.command == "verify":
            return _verify(client)
        if args.command == "categories":
            return _categories(client, per_page=args.per_page, max_batches=args.max_batches)
    except (httpx.HTTPError, TypeError, ValueError, RuntimeError) as exc:
        print(f"cb-wp: {exc}", file=sys.stderr)
        return 1
    parser.error(f"unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
