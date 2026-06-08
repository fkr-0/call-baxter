from __future__ import annotations

from pydantic import BaseModel
from pydantic_settings import BaseSettings, CliPositionalArg, CliSubCommand, SettingsConfigDict, get_subcommand


class Health(BaseModel):
    def cli_cmd(self) -> None:
        print('would fetch runtime health')


class EventShow(BaseModel):
    kind: CliPositionalArg[str]

    def cli_cmd(self) -> None:
        print(f'would show event context for {self.kind}')


class EventGroup(BaseModel):
    show: CliSubCommand[EventShow]


class ContextGroup(BaseModel):
    event: CliSubCommand[EventGroup]


class IngressRun(BaseModel):
    name: str
    payload_file: str

    def cli_cmd(self) -> None:
        print(f'would run ingress {self.name} with {self.payload_file}')


class IngressGroup(BaseModel):
    run: CliSubCommand[IngressRun]


class CliExample(BaseSettings):
    model_config = SettingsConfigDict(
        cli_parse_args=True,
        cli_kebab_case=True,
        cli_implicit_flags=True,
    )

    config_file: str
    health: CliSubCommand[Health]
    context: CliSubCommand[ContextGroup]
    ingress: CliSubCommand[IngressGroup]


def resolve_leaf(model: BaseModel) -> BaseModel:
    current = model
    while True:
        child = get_subcommand(current, is_required=False, cli_exit_on_error=False)
        if child is None:
            return current
        current = child


if __name__ == '__main__':
    leaf = resolve_leaf(CliExample())
    leaf.cli_cmd()
