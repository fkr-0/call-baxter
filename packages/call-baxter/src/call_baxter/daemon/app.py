from __future__ import annotations

from pathlib import Path
from typing import Any
import os

import uvicorn
from fastapi import Body, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, CliApp, SettingsConfigDict

from ..config import RuntimeFileConfig
from ..models import ActionInvocation, EventEnvelope
from ..runtime import RuntimeApp, build_runtime


class PollerPayload(BaseModel):
    """Payload for running a poller with optional configuration."""

    config: dict[str, Any] = Field(
        default_factory=dict, description="Optional poller configuration"
    )


def _unwrap_ingress_body(body: dict[str, Any]) -> dict[str, Any]:
    """Unwrap the payload from an ingress/webhook body."""
    payload = body.get("payload")
    if isinstance(payload, dict):
        return payload
    return body


def _read_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    prefix = 'Bearer '
    if not authorization.startswith(prefix):
        return None
    return authorization[len(prefix) :].strip()


def _require_ingress_auth(authorization: str | None, expected_token: str | None) -> None:
    if not expected_token:
        return
    provided = _read_bearer_token(authorization)
    if provided is None:
        raise HTTPException(status_code=401, detail='Missing bearer token')
    if provided != expected_token:
        raise HTTPException(status_code=403, detail='Invalid token')


def _uvicorn_kwargs(*, host: str, port: int, uds: str | None) -> dict[str, Any]:
    """Generate uvicorn kwargs based on whether using UDS or TCP."""
    if uds:
        return {"uds": uds}
    return {"host": host, "port": port}


def create_app(config_file: str, database_url: str | None = None) -> FastAPI:
    """Create and configure the FastAPI application with all endpoints.

    Args:
        config_file: Path to the configuration file
        database_url: Optional database URL override

    Returns:
        Configured FastAPI application
    """
    config = RuntimeFileConfig.load(config_file)
    db_path = database_url or str(
        (Path(config_file).parent / "call-baxter.db").resolve()
    )
    runtime = build_runtime(config, db_path, mode="daemon")
    ingress_token = os.getenv('CALL_BAXTER_INGRESS_TOKEN')
    app = FastAPI(
        title="Call Baxter Daemon",
        version="0.2.0",
        description="Event-driven runtime with plugin system and rule engine",
    )
    app.state.runtime = runtime

    def rt() -> RuntimeApp:
        """Get the runtime instance from app state."""
        return app.state.runtime

    # ============================================================================
    # Health and Status
    # ============================================================================

    @app.get("/v1/health", tags=["Health"])
    def get_health() -> Any:
        """Get daemon health status."""
        return rt().health().model_dump()

    @app.post("/v1/reload", tags=["Health"])
    def post_reload() -> Any:
        """Reload daemon - re-read config, reload plugins, etc."""
        return rt().reload()

    # ============================================================================
    # Plugins and Rules
    # ============================================================================

    @app.get("/v1/plugins", tags=["Plugins"])
    def get_plugins() -> dict[str, Any]:
        """List available plugins."""
        return {"items": rt().list_plugins()}

    @app.get("/v1/rules", tags=["Rules"])
    def get_rules() -> dict[str, Any]:
        """List active rules."""
        return {"items": rt().list_rules()}

    # ============================================================================
    # Context
    # ============================================================================

    @app.get("/v1/context/events", tags=["Context"])
    def get_event_context(kind: str | None = None) -> Any:
        """Get event context - available data for event templates."""
        return rt().event_context(kind)

    @app.get("/v1/context/actions", tags=["Context"])
    def get_action_context(kind: str | None = None) -> Any:
        """Get action context - available data for action templates."""
        return rt().action_context(kind)

    # ============================================================================
    # Events
    # ============================================================================

    @app.get("/v1/events", tags=["Events"])
    def get_events(kind: str | None = None) -> dict[str, Any]:
        """List recent events, optionally filtered by kind."""
        return {"items": rt().list_events(kind)}

    @app.post("/v1/events/publish", tags=["Events"])
    def post_publish(event: EventEnvelope) -> Any:
        """Publish a new event to the runtime."""
        try:
            return rt().publish_event(event).model_dump()
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ============================================================================
    # Actions
    # ============================================================================

    @app.get("/v1/actions", tags=["Actions"])
    def get_actions(kind: str | None = None) -> dict[str, Any]:
        """List available actions, optionally filtered by kind."""
        return {"items": rt().list_actions(kind)}

    @app.post("/v1/actions/execute", tags=["Actions"])
    def post_execute(action: ActionInvocation) -> Any:
        """Execute an action with the given arguments."""
        try:
            action_ref, result = rt().execute_action(action)
            return {"action_ref": action_ref, "result": result.model_dump()}
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ============================================================================
    # Ingress and Webhooks
    # ============================================================================

    @app.get("/v1/ingress", tags=["Ingress"])
    def get_ingress() -> dict[str, Any]:
        """List available ingress points."""
        return {"items": rt().list_ingress()}

    @app.post("/v1/ingress/{name:path}", tags=["Ingress"])
    def post_ingress(
        name: str,
        body: dict[str, Any] = Body(...),
        authorization: str | None = Header(default=None, alias='Authorization'),
    ) -> Any:
        """Run an ingress point with the provided payload."""
        try:
            _require_ingress_auth(authorization, ingress_token)
            return rt().run_ingress(name, _unwrap_ingress_body(body)).model_dump()
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/webhooks/{name:path}", tags=["Ingress"])
    def post_webhook(
        name: str,
        body: dict[str, Any] = Body(...),
        authorization: str | None = Header(default=None, alias='Authorization'),
    ) -> Any:
        """Handle webhook calls - alias for ingress endpoint."""
        try:
            _require_ingress_auth(authorization, ingress_token)
            return rt().run_ingress(name, _unwrap_ingress_body(body)).model_dump()
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ============================================================================
    # Pollers
    # ============================================================================

    @app.get("/v1/pollers", tags=["Pollers"])
    def get_pollers() -> dict[str, Any]:
        """List available pollers."""
        return {"items": rt().list_pollers()}

    @app.post("/v1/pollers/{name:path}/run", tags=["Pollers"])
    def post_poller(name: str, body: PollerPayload) -> Any:
        """Run a poller by name with optional configuration."""
        try:
            return rt().run_poller(name, body.config).model_dump()
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/poll/{name:path}", tags=["Pollers"])
    def post_poll(name: str, body: PollerPayload) -> Any:
        """Poll once - alias for pollers run endpoint."""
        try:
            return rt().run_poller(name, body.config).model_dump()
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ============================================================================
    # Schedules
    # ============================================================================

    @app.get("/v1/schedules", tags=["Schedules"])
    def get_schedules() -> dict[str, Any]:
        """List all schedules."""
        return {"items": rt().db.list_schedules()}

    @app.post("/v1/schedules/sync", tags=["Schedules"])
    def post_schedule_sync() -> dict[str, Any]:
        """Sync schedules - re-evaluate definitions and update state."""
        return {"items": rt().sync_schedules()}

    @app.post("/v1/schedules/run-due", tags=["Schedules"])
    def post_schedule_run_due() -> dict[str, Any]:
        """Run all schedules that are currently due."""
        return {"items": rt().run_due_schedules()}

    return app


# ============================================================================
# CLI
# ============================================================================


class DaemonSettings(BaseSettings):
    """Settings for the Call Baxter daemon.

    The daemon provides an HTTP API for managing plugins, rules, events,
    actions, ingress points, pollers, and schedules.
    """

    model_config = SettingsConfigDict(
        cli_prog_name="call-baxterd",
        cli_kebab_case=True,
        cli_implicit_flags=True,
    )

    config_file: str = Field(description="Path to configuration file")
    database_url: str | None = Field(default=None, description="Override database URL")
    host: str = Field(
        default="127.0.0.1", description="Host to bind the HTTP server to"
    )
    port: int = Field(default=8943, description="Port to bind the HTTP server to")
    uds: str | None = Field(
        default=None,
        description="Bind the daemon HTTP server to a Unix domain socket path (overrides host/port)",
    )

    def cli_cmd(self) -> None:
        """Start the daemon HTTP server."""
        app = create_app(self.config_file, self.database_url)
        uvicorn_kwargs = _uvicorn_kwargs(host=self.host, port=self.port, uds=self.uds)
        uvicorn.run(app, **uvicorn_kwargs)


def main(argv: list[str] | None = None) -> None:
    """Main entry point for the Call Baxter daemon."""
    if not argv:
        argv = ["--help"]
    CliApp.run(DaemonSettings)
