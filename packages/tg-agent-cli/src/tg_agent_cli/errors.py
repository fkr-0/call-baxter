class TgCliError(Exception):
    """Base project exception."""


class RefError(TgCliError):
    """Raised when a stable ref cannot be parsed or resolved."""


class TelegramApiError(TgCliError):
    """Raised when the Telegram Bot API returns an error."""


class JsonFieldDecodeError(TgCliError):
    """Raised when a stored JSON column cannot be decoded."""

    def __init__(self, field_name: str, record_ref: str | None = None):
        location = f' for {record_ref}' if record_ref else ''
        super().__init__(f'could not decode JSON field {field_name!r}{location}')
        self.field_name = field_name
        self.record_ref = record_ref
