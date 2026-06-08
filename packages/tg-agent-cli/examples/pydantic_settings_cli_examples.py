from __future__ import annotations

from pydantic import BaseModel
from pydantic_settings import BaseSettings, CliPositionalArg, CliSubCommand, SettingsConfigDict, get_subcommand


class ShowWebhook(BaseModel):
    def cli_cmd(self) -> None:
        print('would call getWebhookInfo here')


class SetWebhook(BaseModel):
    url: str

    def cli_cmd(self) -> None:
        print(f'would set webhook to {self.url}')


class WebhookGroup(BaseModel):
    show: CliSubCommand[ShowWebhook]
    set: CliSubCommand[SetWebhook]


class ShowMessage(BaseModel):
    message_ref: CliPositionalArg[str]

    def cli_cmd(self) -> None:
        print(f'would show {self.message_ref}')


class MessageGroup(BaseModel):
    show: CliSubCommand[ShowMessage]


class PollOnce(BaseModel):
    timeout_seconds: int = 20
    allowed_updates: str | None = None

    def cli_cmd(self) -> None:
        print(f'would poll updates with timeout={self.timeout_seconds} allowed={self.allowed_updates}')


class PollSchedulesAdd(BaseModel):
    name: str
    interval_seconds: int

    def cli_cmd(self) -> None:
        print(f'would create schedule {self.name} every {self.interval_seconds}s')


class PollSchedulesGroup(BaseModel):
    add: CliSubCommand[PollSchedulesAdd]


class PollGroup(BaseModel):
    once: CliSubCommand[PollOnce]
    schedules: CliSubCommand[PollSchedulesGroup]


class ExampleCli(BaseSettings):
    model_config = SettingsConfigDict(
        cli_parse_args=True,
        cli_kebab_case=True,
        cli_implicit_flags=True,
    )

    database_url: str = './state.db'
    webhook: CliSubCommand[WebhookGroup]
    message: CliSubCommand[MessageGroup]
    poll: CliSubCommand[PollGroup]


def resolve_leaf(model: BaseModel) -> BaseModel:
    current = model
    while True:
        child = get_subcommand(current, is_required=False, cli_exit_on_error=False)
        if child is None:
            return current
        current = child


if __name__ == '__main__':
    leaf = resolve_leaf(ExampleCli())
    leaf.cli_cmd()
