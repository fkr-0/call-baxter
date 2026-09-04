from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any
import dotenv
from pydantic import BaseModel, Field
from pydantic_settings import (
    BaseSettings,
    CliApp,
    CliPositionalArg,
    CliSubCommand,
    SettingsConfigDict,
)

from ..client import build_client, load_payload_file
from ..models import ActionInvocation, EventEnvelope

# Context variable to pass root CLI to subcommands
_root_cli: ContextVar[CallbackCli] = ContextVar("_root_cli")


def get_root_cli() -> CallbackCli:
    """Get the current root CLI instance."""
    return _root_cli.get()


def _format_output(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, default=str)


# ============================================================================
# Health and Status Commands
# ============================================================================


class HealthCmd(BaseModel):
    """Check health of the Call Baxter daemon."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().health()
        print(_format_output(result))
        if result.get("ok") is not True:
            raise SystemExit(1)


class ReloadCmd(BaseModel):
    """Reload Call Baxter daemon - re-read config, reload plugins, etc."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().reload()
        print(_format_output(result))


# ============================================================================
# Plugin Commands
# ============================================================================


class PluginsListCmd(BaseModel):
    """List available plugins, optionally filtered by kind."""

    kind: str | None = Field(default=None, description="Filter plugins by kind")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().list_plugins()}
        print(_format_output(result))


class PluginsGroup(BaseModel):
    """Manage plugins - list available plugins and their capabilities."""

    list: CliSubCommand[PluginsListCmd] = Field(
        description="List available plugins, optionally filtered by kind"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Policy Audit Commands
# ============================================================================


class PolicyOutcomesCmd(BaseModel):
    """List bounded policy decisions with persisted event/action correlation."""

    event_ref: str | None = Field(default=None, description="Filter by persisted event ref")
    rule_id: str | None = Field(default=None, description="Filter by rule id")
    outcome: str | None = Field(default=None, description="Filter by policy outcome")
    limit: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Maximum outcomes and linked actions per event to return",
    )

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().list_policy_outcomes(
            event_ref=self.event_ref,
            rule_id=self.rule_id,
            outcome=self.outcome,
            limit=self.limit,
        )
        print(_format_output(result))


class PolicySimulateCmd(BaseModel):
    """Simulate a persisted event under current policy without executing actions."""

    event_ref: CliPositionalArg[str] = Field(description="Persisted event ref to simulate")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        print(_format_output(root.client().simulate_policy(self.event_ref)))


class PolicyReplayCmd(BaseModel):
    """Replay durable historical policy evidence without executing actions."""

    event_ref: CliPositionalArg[str] = Field(description="Persisted event ref to replay")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        print(_format_output(root.client().replay_policy(self.event_ref)))


class PolicyReplayEligibilityCmd(BaseModel):
    """Explain whether recorded selected action chains satisfy replay prerequisites."""

    event_ref: CliPositionalArg[str] = Field(description="Persisted event ref to inspect")
    limit: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Maximum recorded actions to inspect",
    )

    def cli_cmd(self) -> None:
        root = get_root_cli()
        print(
            _format_output(
                root.client().action_replay_eligibility(self.event_ref, limit=self.limit)
            )
        )


class PolicyGroup(BaseModel):
    """Inspect, simulate, and historically replay policy decisions without action replay."""

    outcomes: CliSubCommand[PolicyOutcomesCmd] = Field(
        description="List bounded persisted policy outcomes"
    )
    simulate: CliSubCommand[PolicySimulateCmd] = Field(
        description="Simulate a persisted event under current policy"
    )
    replay: CliSubCommand[PolicyReplayCmd] = Field(
        description="Replay durable historical policy evidence for a persisted event"
    )
    replay_eligibility: CliSubCommand[PolicyReplayEligibilityCmd] = Field(
        description="Explain action replay safety prerequisites for recorded selected chains"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Rule Commands
# ============================================================================


class RulesListCmd(BaseModel):
    """List active rules, optionally filtered by kind."""

    kind: str | None = Field(default=None, description="Filter rules by kind")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().list_rules()}
        print(_format_output(result))


class RulesGroup(BaseModel):
    """Manage rules - list active rules and their configurations."""

    list: CliSubCommand[RulesListCmd] = Field(
        description="List active rules, optionally filtered by kind"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Context Commands
# ============================================================================


class EventContextListCmd(BaseModel):
    """List available event contexts - the data that can be used in event templates, conditions, and actions."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().event_context()
        print(_format_output(result))


class EventContextShowCmd(BaseModel):
    """Show details of a specific event context by kind."""

    kind: CliPositionalArg[str] = Field(description="The kind of event context to show")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().event_context(self.kind)
        print(_format_output(result))


class EventContextGroup(BaseModel):
    """Query event contexts - data available for event templates, conditions, and actions."""

    list: CliSubCommand[EventContextListCmd] = Field(
        description="List available event contexts - the data that can be used in event templates, conditions, and actions"
    )
    show: CliSubCommand[EventContextShowCmd] = Field(
        description="Show details of a specific event context by kind"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


class ActionContextListCmd(BaseModel):
    """List available action contexts - the data that can be used in action templates and conditions."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().action_context()
        print(_format_output(result))


class ActionContextShowCmd(BaseModel):
    """Show details of a specific action context by kind."""

    kind: CliPositionalArg[str] = Field(
        description="The kind of action context to show"
    )

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().action_context(self.kind)
        print(_format_output(result))


class ActionContextGroup(BaseModel):
    """Query action contexts - data available for action templates and conditions."""

    list: CliSubCommand[ActionContextListCmd] = Field(
        description="List available action contexts - the data that can be used in action templates and conditions"
    )
    show: CliSubCommand[ActionContextShowCmd] = Field(
        description="Show details of a specific action context by kind"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


class ContextGroup(BaseModel):
    """Query available contexts - event and action data for templates and conditions."""

    event: CliSubCommand[EventContextGroup] = Field(
        description="Commands related to event contexts - the data that can be used in event templates, conditions, and actions"
    )
    action: CliSubCommand[ActionContextGroup] = Field(
        description="Commands related to action contexts - the data that can be used in action templates and conditions"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Event Commands
# ============================================================================


class EventsListCmd(BaseModel):
    """List recent events, optionally filtered by kind."""

    kind: str | None = Field(default=None, description="Filter events by kind")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().list_events(self.kind)}
        print(_format_output(result))


class EventsPublishCmd(BaseModel):
    """Publish a new event - provide kind, source, and attributes file."""

    kind: str = Field(description="Event kind/type")
    source: str = Field(description="Event source identifier")
    attrs_file: str = Field(description="Path to JSON file containing event attributes")
    subject_ref: str | None = Field(
        default=None, description="Optional subject reference"
    )
    occurred_at: str | None = Field(
        default=None, description="Optional ISO format timestamp (defaults to now)"
    )
    cancel_propagation: bool = Field(
        default=False, description="Cancel further rule processing for this event"
    )

    def cli_cmd(self) -> None:
        root = get_root_cli()
        event = EventEnvelope(
            source=self.source,
            kind=self.kind,
            subject_ref=self.subject_ref,
            occurred_at=(
                datetime.fromisoformat(self.occurred_at)
                if self.occurred_at
                else datetime.now(timezone.utc)
            ),
            attrs=load_payload_file(self.attrs_file),
            cancel_propagation=self.cancel_propagation,
        )
        result = root.client().publish_event(event)
        print(_format_output(result))


class EventsReingestTelegramCmd(BaseModel):
    """Re-run telegram.update ingress from a stored Telegram event's raw update."""

    event_ref: CliPositionalArg[str] = Field(
        description="Persisted Telegram event ref containing attrs.raw_update"
    )

    def cli_cmd(self) -> None:
        root = get_root_cli()
        raw_update = _stored_telegram_raw_update(root.client(), self.event_ref)
        result = root.client().run_ingress("telegram.update", raw_update)
        print(_format_output(result))


def _stored_telegram_raw_update(client: Any, event_ref: str) -> dict[str, Any]:
    for event in client.list_events():
        if event.get("ref") != event_ref:
            continue
        attrs = event.get("attrs") or {}
        raw_update = attrs.get("raw_update")
        if not isinstance(raw_update, dict):
            raise SystemExit(f"{event_ref} does not contain attrs.raw_update")
        return raw_update
    raise SystemExit(f"event not found: {event_ref}")


class EventsGroup(BaseModel):
    """Query and publish events."""

    list: CliSubCommand[EventsListCmd] = Field(
        description="List recent events, optionally filtered by kind"
    )
    publish: CliSubCommand[EventsPublishCmd] = Field(
        description="Publish a new event - provide kind, source, and attributes file"
    )
    reingest_telegram: CliSubCommand[EventsReingestTelegramCmd] = Field(
        description="Re-run telegram.update ingress from a stored Telegram event"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Action Commands
# ============================================================================


class ActionsListCmd(BaseModel):
    """List available actions, optionally filtered by kind."""

    kind: str | None = Field(default=None, description="Filter actions by kind")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().list_actions(self.kind)}
        print(_format_output(result))


class ActionsExecuteCmd(BaseModel):
    """Execute an action by kind with provided arguments from a file."""

    kind: str = Field(description="Action kind/type")
    args_file: str = Field(description="Path to JSON file containing action arguments")
    subject_ref: str | None = Field(
        default=None, description="Optional subject reference"
    )

    def cli_cmd(self) -> None:
        root = get_root_cli()
        action = ActionInvocation(
            kind=self.kind,
            subject_ref=self.subject_ref,
            args=load_payload_file(self.args_file),
        )
        result = root.client().execute_action(action)
        print(_format_output(result))


class ActionsGroup(BaseModel):
    """Query available actions and execute actions with arguments."""

    list: CliSubCommand[ActionsListCmd] = Field(
        description="List available actions, optionally filtered by kind"
    )
    execute: CliSubCommand[ActionsExecuteCmd] = Field(
        description="Execute an action by kind with provided arguments"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Ingress Commands
# ============================================================================


class IngressListCmd(BaseModel):
    """List available ingress points."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().list_ingress()}
        print(_format_output(result))


class IngressRunCmd(BaseModel):
    """Run an ingress point by name with provided payload."""

    name: str = Field(description="Name of the ingress point to run")
    payload_file: str = Field(description="Path to JSON file containing the payload")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().run_ingress(
            self.name, load_payload_file(self.payload_file)
        )
        print(_format_output(result))


class IngressRunsListCmd(BaseModel):
    """List recorded ingress runs."""

    ingress_name: str | None = Field(default=None, description="Filter by ingress name")
    limit: int = Field(default=100, ge=1, le=500, description="Maximum runs to return")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {
            "items": root.client().list_ingress_runs(
                ingress_name=self.ingress_name,
                limit=self.limit,
            )
        }
        print(_format_output(result))


class IngressReingestCmd(BaseModel):
    """Re-run a recorded ingress payload through its original ingress point."""

    ingress_ref: CliPositionalArg[str] = Field(description="Recorded ingress run ref")

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = root.client().reingest_ingress(self.ingress_ref)
        print(_format_output(result))


class IngressGroup(BaseModel):
    """Manage ingress points - external entry points for triggering events."""

    list: CliSubCommand[IngressListCmd] = Field(
        description="List available ingress points"
    )
    runs: CliSubCommand[IngressRunsListCmd] = Field(
        description="List recorded ingress runs"
    )
    run: CliSubCommand[IngressRunCmd] = Field(
        description="Run an ingress point by name with provided payload"
    )
    reingest: CliSubCommand[IngressReingestCmd] = Field(
        description="Re-run a recorded ingress payload through its original ingress point"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Poller Commands
# ============================================================================


class PollersListCmd(BaseModel):
    """List available pollers."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().list_pollers()}
        print(_format_output(result))


class PollersRunCmd(BaseModel):
    """Run a poller by name with optional configuration."""

    name: str = Field(description="Name of the poller to run")
    config_file: str | None = Field(
        default=None, description="Path to optional JSON config file"
    )

    def cli_cmd(self) -> None:
        root = get_root_cli()
        cfg = load_payload_file(self.config_file) if self.config_file else {}
        result = root.client().run_poller(self.name, cfg)
        print(_format_output(result))


class PollersGroup(BaseModel):
    """Manage pollers - scheduled tasks that poll external sources."""

    list: CliSubCommand[PollersListCmd] = Field(description="List available pollers")
    run: CliSubCommand[PollersRunCmd] = Field(
        description="Run a poller by name with optional config"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Schedule Commands
# ============================================================================


class SchedulesListCmd(BaseModel):
    """List all schedules."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().list_schedules()}
        print(_format_output(result))


class SchedulesSyncCmd(BaseModel):
    """Sync schedules - re-evaluate schedule definitions and update internal state."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().sync_schedules()}
        print(_format_output(result))


class SchedulesRunDueCmd(BaseModel):
    """Run due schedules - execute schedules that are currently due."""

    def cli_cmd(self) -> None:
        root = get_root_cli()
        result = {"items": root.client().run_due_schedules()}
        print(_format_output(result))


class SchedulesGroup(BaseModel):
    """Manage schedules - timed tasks for executing actions."""

    list: CliSubCommand[SchedulesListCmd] = Field(description="List all schedules")
    sync: CliSubCommand[SchedulesSyncCmd] = Field(
        description="Sync schedules - re-evaluate all schedule definitions and update internal state"
    )
    run_due: CliSubCommand[SchedulesRunDueCmd] = Field(
        description="Run due schedules - execute all schedules that are currently due"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Main CLI Settings
# ============================================================================


class CallbackCli(BaseSettings, cli_parse_args=True):
    """Call Baxter CLI - interact with the Call Baxter daemon to manage plugins,
    rules, events, actions, and more.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        cli_prog_name="call-baxter",
        cli_enforce_required=False,
        cli_implicit_flags=True,
        cli_use_class_docs_for_groups=True,
        cli_kebab_case=True,
    )

    config_file: str = Field(
        description=(
            "Path to YAML configuration; string values support ${VAR} and "
            "${VAR:-default} expansion"
        )
    )
    database_url: str | None = Field(default=None, description="Override database URL")
    daemon_url: str | None = Field(
        default=None,
        description=(
            "Override daemon URL; use http://host:port or http+unix:///path/to/socket"
        ),
    )
    daemon_api_key: str | None = Field(
        default=None,
        description=(
            "Bearer token for daemon admin endpoints; defaults to "
            "CALL_BAXTER_API_KEY"
        ),
    )
    output: str = Field(default="json", description="Output format")

    health: CliSubCommand[HealthCmd] = Field(
        description="Check health of the Call Baxter daemon"
    )
    reload: CliSubCommand[ReloadCmd] = Field(
        description="Reload Call Baxter daemon - re-read config, reload plugins"
    )
    plugins: CliSubCommand[PluginsGroup] = Field(
        description="Manage plugins - list available plugins"
    )
    rules: CliSubCommand[RulesGroup] = Field(
        description="Manage rules - list active rules"
    )
    policy: CliSubCommand[PolicyGroup] = Field(
        description="Inspect policy outcomes and run read-only simulations"
    )
    context: CliSubCommand[ContextGroup] = Field(
        description="Query available contexts - event and action data"
    )
    events: CliSubCommand[EventsGroup] = Field(description="Query and publish events")
    actions: CliSubCommand[ActionsGroup] = Field(
        description="Query available actions and execute actions"
    )
    ingress: CliSubCommand[IngressGroup] = Field(
        description="Manage ingress points - external entry points"
    )
    pollers: CliSubCommand[PollersGroup] = Field(
        description="Manage pollers - scheduled tasks that poll external sources"
    )
    schedules: CliSubCommand[SchedulesGroup] = Field(
        description="Manage schedules - timed tasks for executing actions"
    )

    def client(self):
        return build_client(
            self.config_file,
            self.database_url,
            self.daemon_url,
            self.daemon_api_key,
        )

    def cli_cmd(self) -> None:
        token = _root_cli.set(self)
        try:
            CliApp.run_subcommand(self)
        finally:
            _root_cli.reset(token)


def main(argv: list[str] | None = None) -> None:
    """Main entry point for the Call Baxter CLI."""
    if not argv:
        argv = ["--help"]
    CliApp.run(CallbackCli)


def run_cli(argv: list[str]) -> str:
    """Helper for testing - runs CLI and returns output as string."""
    if not argv:
        argv = ["--help"]
    output = io.StringIO()
    with redirect_stdout(output):
        try:
            CliApp.run(CallbackCli, cli_args=argv)
        except SystemExit as exc:
            if exc.code not in {None, 0}:
                raise
    return output.getvalue()


dotenv.load_dotenv()
