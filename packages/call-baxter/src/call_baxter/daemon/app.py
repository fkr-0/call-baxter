from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import hmac
import logging
from pathlib import Path
from typing import Any
import os

import uvicorn
from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, CliApp, SettingsConfigDict

from ..config import RuntimeFileConfig
from ..models import ActionInvocation, EventEnvelope
from ..rule_validation import dry_run_rule_source, save_rule_draft_source, validate_rule_source
from ..runtime import RuntimeApp, build_runtime
from ..ui import (
    render_dashboard,
    render_rule_detail_page,
    render_rule_draft_detail_page,
    render_rule_drafts_page,
    render_rule_editor_page,
    render_rules_page,
)


_log = logging.getLogger(__name__)


class RuleValidationPayload(BaseModel):
    """Payload for validating a draft rule without saving it."""

    source: str


class RuleDryRunPayload(BaseModel):
    """Payload for previewing whether a draft rule matches a sample event."""

    source: str
    event: dict[str, Any] = Field(default_factory=dict)


class RuleDraftSavePayload(BaseModel):
    """Payload for saving a validated draft rule without activating it."""

    source: str
    name: str | None = None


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
    scheme, separator, credentials = authorization.partition(" ")
    if not separator or scheme.casefold() != "bearer":
        return None
    token = credentials.strip()
    return token or None


def _require_ingress_auth(authorization: str | None, expected_token: str | None) -> None:
    if not expected_token:
        return
    provided = _read_bearer_token(authorization)
    if provided is None:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    if not hmac.compare_digest(provided, expected_token):
        raise HTTPException(status_code=403, detail="Invalid token")


def _is_ingress_execution_path(path: str) -> bool:
    return path.startswith("/v1/ingress/") or path.startswith("/v1/webhooks/")


def _uvicorn_kwargs(*, host: str, port: int, uds: str | None) -> dict[str, Any]:
    """Generate uvicorn kwargs based on whether using UDS or TCP."""
    if uds:
        return {"uds": uds}
    return {"host": host, "port": port}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


async def _run_schedule_loop(
    runtime: RuntimeApp,
    *,
    interval_seconds: float,
    stop_event: asyncio.Event,
) -> None:
    """Run due schedules continuously without blocking the ASGI event loop."""
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(runtime.run_due_schedules)
        except Exception:
            _log.exception("Background schedule tick failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except TimeoutError:
            continue


def create_app(config_file: str, database_url: str | None = None) -> FastAPI:
    """Create and configure the FastAPI application with all endpoints.

    Args:
        config_file: Path to the configuration file
        database_url: Optional database URL override

    Returns:
        Configured FastAPI application
    """
    config = RuntimeFileConfig.load(config_file)
    db_path = database_url or str((Path(config_file).parent / "call-baxter.db").resolve())
    runtime = build_runtime(config, db_path, mode="daemon")
    ingress_token = os.getenv("CALL_BAXTER_INGRESS_TOKEN")
    api_key = os.getenv("CALL_BAXTER_API_KEY")
    scheduler_enabled = _env_bool("CALL_BAXTER_SCHEDULER_ENABLED", True)
    scheduler_tick_seconds = max(
        0.1,
        float(os.getenv("CALL_BAXTER_SCHEDULER_TICK_SECONDS", "1.0")),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop_event: asyncio.Event | None = None
        task: asyncio.Task[None] | None = None
        if scheduler_enabled:
            stop_event = asyncio.Event()
            task = asyncio.create_task(
                _run_schedule_loop(
                    runtime,
                    interval_seconds=scheduler_tick_seconds,
                    stop_event=stop_event,
                ),
                name="call-baxter-schedule-runner",
            )
            app.state.schedule_stop_event = stop_event
            app.state.schedule_task = task
        try:
            yield
        finally:
            if stop_event is not None:
                stop_event.set()
            if task is not None:
                try:
                    await asyncio.wait_for(task, timeout=5.0)
                except TimeoutError:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

    app = FastAPI(
        title="Call Baxter Daemon",
        version="0.6.1",  # kept in sync with pyproject.toml
        description="Event-driven runtime with plugin system and rule engine",
        lifespan=lifespan,
    )
    app.state.runtime = runtime

    @app.middleware("http")
    async def require_admin_api_key(request: Request, call_next):
        path = request.url.path
        admin_path = (
            (path.startswith("/v1/") and not _is_ingress_execution_path(path))
            or path == "/ui"
            or path.startswith("/ui/")
        )
        if admin_path:
            try:
                _require_ingress_auth(request.headers.get("Authorization"), api_key)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return await call_next(request)

    def rt() -> RuntimeApp:
        """Get the runtime instance from app state."""
        return app.state.runtime

    # ============================================================================
    # Read-only UI
    # ============================================================================

    @app.get("/ui", response_class=HTMLResponse, tags=["UI"])
    def get_ui() -> str:
        """Render the read-only Baxter Console dashboard."""
        return render_dashboard(rt())

    @app.get("/ui/rules", response_class=HTMLResponse, tags=["UI"])
    def get_ui_rules() -> str:
        """Render the read-only Baxter rules console."""
        return render_rules_page(rt())

    @app.get("/ui/rules/new", response_class=HTMLResponse, tags=["UI"])
    def get_ui_new_rule() -> str:
        """Render a draft-only rule editor with validation preview wiring."""
        return render_rule_editor_page()

    @app.get("/ui/rules/drafts", response_class=HTMLResponse, tags=["UI"])
    def get_ui_rule_drafts() -> str:
        """Render saved inactive rule drafts."""
        return render_rule_drafts_page(Path(config_file).parent / "rule-drafts")

    @app.get("/ui/rules/drafts/{draft_id}", response_class=HTMLResponse, tags=["UI"])
    def get_ui_rule_draft_detail(draft_id: str) -> str:
        """Render a read-only detail view for one inactive rule draft."""
        rendered = render_rule_draft_detail_page(Path(config_file).parent / "rule-drafts", draft_id)
        if rendered is None:
            raise HTTPException(status_code=404, detail=f"unknown rule draft: {draft_id}")
        return rendered

    @app.get("/ui/rules/{rule_id}", response_class=HTMLResponse, tags=["UI"])
    def get_ui_rule_detail(rule_id: str) -> str:
        """Render a read-only detail view for a single rule."""
        for rule in rt().list_rules():
            if rule.get("id") == rule_id:
                return render_rule_detail_page(rule)
        raise HTTPException(status_code=404, detail=f"unknown rule: {rule_id}")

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
        try:
            return rt().reload()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"reload failed: {exc}") from exc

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

    @app.post("/v1/rules/validate", tags=["Rules"])
    def post_validate_rule(payload: RuleValidationPayload) -> dict[str, Any]:
        """Validate a draft rule YAML document without saving it."""
        return validate_rule_source(payload.source)

    @app.post("/v1/rules/dry-run", tags=["Rules"])
    def post_dry_run_rule(payload: RuleDryRunPayload) -> dict[str, Any]:
        """Preview whether a draft rule matches a sample event without saving it."""
        return dry_run_rule_source(payload.source, payload.event)

    @app.post("/v1/rules/drafts", tags=["Rules"])
    def post_save_rule_draft(payload: RuleDraftSavePayload) -> dict[str, Any]:
        """Save a validated draft rule without activating or reloading it."""
        drafts_dir = Path(config_file).parent / "rule-drafts"
        return save_rule_draft_source(payload.source, drafts_dir, payload.name)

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
        authorization: str | None = Header(default=None, alias="Authorization"),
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
        authorization: str | None = Header(default=None, alias="Authorization"),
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
    host: str = Field(default="127.0.0.1", description="Host to bind the HTTP server to")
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
    CliApp.run(DaemonSettings, cli_args=argv)
