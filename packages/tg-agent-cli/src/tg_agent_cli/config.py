from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
import dotenv

dotenv.load_dotenv()


class OutputDefaults(BaseModel):
    format: Literal["short", "json", "yaml", "table"] = "short"
    color: bool = True


class MediaDefaults(BaseModel):
    storage_mode: Literal["skip", "file", "blob"] = "file"
    base_dir: str = "~/.local/share/tg-agent-cli/media"


class PollDefaults(BaseModel):
    timeout_seconds: int = 20
    limit: int = 100
    allowed_updates: list[str] = Field(
        default_factory=lambda: [
            "message",
            "edited_message",
            "channel_post",
            "edited_channel_post",
            "callback_query",
            "message_reaction",
        ]
    )


class AppSettings(BaseSettings):
    """Shared application settings for CLI and daemon."""

    model_config = SettingsConfigDict(
        env_prefix="TGCLI_",
        # env_file="~/.config/tg-agent-cli/.env",
        # env_nested_delimiter="__",
        extra="ignore",
        cli_parse_args=False,
        cli_kebab_case=True,
        cli_implicit_flags=True,
    )

    database_url: str = "~/.local/share/tg-agent-cli/state.db"
    bot_token: str | None = None
    api_base: str = "https://api.telegram.org"
    output: OutputDefaults = Field(default_factory=OutputDefaults)
    media: MediaDefaults = Field(default_factory=MediaDefaults)
    poll: PollDefaults = Field(default_factory=PollDefaults)


def resolve_database_path(database_url: str) -> Path:
    raw = database_url.strip()
    if raw.startswith("sqlite:"):
        if not raw.startswith("sqlite:///"):
            raise ValueError(
                "SQLite database URLs must use sqlite:///absolute/path.db or a bare path"
            )
        parsed = urlsplit(raw)
        if parsed.scheme != "sqlite" or parsed.netloc:
            raise ValueError(
                "SQLite database URLs must use sqlite:///absolute/path.db or a bare path"
            )
        if parsed.query or parsed.fragment or not parsed.path:
            raise ValueError(
                "SQLite database URLs cannot contain query/fragment data and must include a path"
            )
        raw = unquote(parsed.path)
    return Path(raw).expanduser().resolve()


def resolve_media_path(base_dir: str | Path) -> Path:
    return Path(base_dir).expanduser().resolve()


APP_SETTINGS = AppSettings()
