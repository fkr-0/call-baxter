class TgCliError(Exception):
    """Base project exception."""


class RefError(TgCliError):
    """Raised when a stable ref cannot be parsed or resolved."""


class TelegramApiError(TgCliError):
    """Raised when the Telegram Bot API returns an error."""
