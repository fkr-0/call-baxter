from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import hmac
import logging
from pathlib import Path
from typing import Any
import os
from uuid import uuid4

import uvicorn
from fastapi import Body, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, CliApp, SettingsConfigDict

from ..config import RuntimeFileConfig, operator_config_view
from ..models import ActionInvocation, EventEnvelope
from ..rule_validation import dry_run_rule_source, save_rule_draft_source, validate_rule_source
from ..runtime import RuntimeApp, build_runtime
from ..runtime_policy import PolicyReadService
from ..ui import (
    render_dashboard,
    render_rule_detail_page,
    render_rule_draft_detail_page,
    render_rule_drafts_page,
    render_rule_editor_page,
    render_rules_page,
)


_log = logging.getLogger(__name__)
_service_log = logging.getLogger("uvicorn.error")


class _HealthAccessFilter(logging.Filter):
    """Suppress successful health-probe access lines without hiding other requests."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) < 5:
            return True
        method = str(args[1]).upper()
        path = str(args[2]).split("?", 1)[0]
        try:
            status = int(str(args[4]))
        except (TypeError, ValueError):
            return True
        return not (method == "GET" and path == "/v1/health" and 200 <= status < 300)


def _install_health_access_filter() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if any(isinstance(item, _HealthAccessFilter) for item in access_logger.filters):
        return
    access_logger.addFilter(_HealthAccessFilter())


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
    return (
        path.startswith("/v1/ingress/")
        and not path.startswith("/v1/ingress/results/")
    ) or path.startswith("/v1/webhooks/")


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
            results = await asyncio.to_thread(runtime.run_due_schedules)
            for result in results:
                error = result.get("error")
                if error:
                    _service_log.error(
                        "Schedule run failed: name=%s poller=%s error=%s",
                        result.get("name"),
                        result.get("poller"),
                        error,
                    )
                    continue
                emitted_refs = result.get("emitted_refs") or []
                _service_log.info(
                    "Schedule run completed: name=%s poller=%s emitted=%d",
                    result.get("name"),
                    result.get("poller"),
                    len(emitted_refs),
                )
                heartbeat_warning = result.get("lease_heartbeat_warning")
                if heartbeat_warning:
                    _service_log.warning(
                        "Schedule lease heartbeat warning: name=%s warning=%s",
                        result.get("name"),
                        heartbeat_warning,
                    )
        except Exception:
            _service_log.exception("Background schedule tick failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except TimeoutError:
            continue


async def _run_config_reload_loop(
    runtime: RuntimeApp,
    *,
    config_path: Path,
    interval_seconds: float,
    stop_event: asyncio.Event,
) -> None:
    """Reload a validated runtime configuration after an on-disk change."""
    try:
        last_signature: tuple[int, int, int] | None = (
            config_path.stat().st_ino,
            config_path.stat().st_mtime_ns,
            config_path.stat().st_size,
        )
    except OSError:
        last_signature = None

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            continue
        except TimeoutError:
            pass

        try:
            stat = config_path.stat()
            signature: tuple[int, int, int] | None = (
                stat.st_ino,
                stat.st_mtime_ns,
                stat.st_size,
            )
        except OSError:
            signature = None
        if signature == last_signature:
            continue
        last_signature = signature
        if signature is None:
            _service_log.warning("Runtime config disappeared; keeping active configuration: %s", config_path)
            continue
        try:
            result = await asyncio.to_thread(runtime.reload)
        except Exception:
            _service_log.exception("Automatic runtime config reload failed; keeping active configuration")
        else:
            _service_log.info("Runtime config reloaded automatically: %s", result)


def _ingress_exists(runtime: RuntimeApp, name: str) -> bool:
    return any(item.get("name") == name for item in runtime.list_ingress())


def _action_summaries(runtime: RuntimeApp, action_refs: list[str]) -> list[dict[str, Any]]:
    wanted = set(action_refs)
    if not wanted:
        return []
    return [
        {
            "ref": item.get("ref"),
            "kind": item.get("kind"),
            "status": item.get("status"),
            "code": (item.get("result") or {}).get("code"),
            "reason": (item.get("result") or {}).get("outputs", {}).get("reason"),
            "error": item.get("error"),
        }
        for item in runtime.list_actions()
        if item.get("ref") in wanted
    ]


def _event_summaries(runtime: RuntimeApp, event_refs: list[str]) -> list[dict[str, Any]]:
    wanted = set(event_refs)
    if not wanted:
        return []
    list_events = getattr(runtime, "list_events", None)
    if not callable(list_events):
        return [{"ref": ref, "source": None, "kind": None} for ref in event_refs]
    return [
        {
            "ref": item.get("ref"),
            "source": item.get("source"),
            "kind": item.get("kind"),
        }
        for item in list_events()
        if item.get("ref") in wanted
    ]


def _payload_kind(payload: dict[str, Any]) -> str:
    explicit = payload.get("kind")
    if isinstance(explicit, str) and explicit:
        return explicit
    for candidate in (
        "message",
        "edited_message",
        "channel_post",
        "edited_channel_post",
        "callback_query",
        "message_reaction",
    ):
        if candidate in payload:
            return candidate
    return "unknown"


async def _process_ingress(
    runtime: RuntimeApp,
    *,
    name: str,
    payload: dict[str, Any],
    receipt_ref: str | None = None,
    receipts: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute blocking ingress work outside the event loop with diagnostics."""
    _log.info(
        "Ingress processing started: name=%s receipt=%s payload_kind=%s",
        name,
        receipt_ref or "sync",
        _payload_kind(payload),
    )
    if receipt_ref is not None and receipts is not None:
        receipts[receipt_ref]["status"] = "processing"
        receipts[receipt_ref]["started_at"] = datetime.now(timezone.utc).isoformat()
    try:
        result = await asyncio.to_thread(runtime.run_ingress, name, payload)
    except Exception as exc:
        if receipt_ref is not None and receipts is not None:
            receipts[receipt_ref].update(
                {
                    "status": "failed",
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "error": str(exc),
                }
            )
        _log.exception("Ingress processing failed: name=%s receipt=%s", name, receipt_ref or "sync")
        raise

    dumped = result.model_dump()
    events = _event_summaries(runtime, result.emitted_refs)
    actions = _action_summaries(runtime, result.action_refs)
    failed_actions = [item for item in actions if item.get("status") != "ok"]
    log = _log.warning if failed_actions else _log.info
    log(
        "Ingress processing completed: name=%s receipt=%s events=%s rules=%d "
        "matched_rule_ids=%s actions=%s",
        name,
        receipt_ref or "sync",
        events,
        len(result.matched_rule_ids),
        result.matched_rule_ids,
        actions,
    )
    if receipt_ref is not None and receipts is not None:
        receipts[receipt_ref].update(
            {
                "status": "complete",
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "result": dumped,
                "actions": actions,
            }
        )
    return dumped


def _trim_receipts(receipts: dict[str, dict[str, Any]], maximum: int = 1000) -> None:
    while len(receipts) >= maximum:
        terminal_ref = next(
            (
                ref
                for ref, receipt in receipts.items()
                if receipt.get("status") in {"complete", "failed"}
            ),
            None,
        )
        if terminal_ref is None:
            break
        receipts.pop(terminal_ref)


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
    scheduler_requested = _env_bool("CALL_BAXTER_SCHEDULER_ENABLED", True)
    scheduler_writer = runtime.schedules.writer_mode
    scheduler_enabled = scheduler_requested and scheduler_writer == "python"
    scheduler_tick_seconds = max(
        0.1,
        float(os.getenv("CALL_BAXTER_SCHEDULER_TICK_SECONDS", "1.0")),
    )
    config_reload_enabled = _env_bool("CALL_BAXTER_CONFIG_RELOAD_ENABLED", True)
    config_reload_seconds = max(
        0.1,
        float(os.getenv("CALL_BAXTER_CONFIG_RELOAD_SECONDS", "1.0")),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Uvicorn configures its access logger immediately before starting the
        # lifespan. Install the filter here as well as in cli_cmd() so the
        # health-probe suppression survives that logger configuration step.
        _install_health_access_filter()
        stop_event = asyncio.Event()
        service_tasks: list[asyncio.Task[None]] = []
        configured_schedules = [
            {
                "name": schedule.get("name"),
                "poller": schedule.get("poller"),
                "enabled": bool(schedule.get("enabled")),
                "interval_seconds": schedule.get("interval_seconds"),
            }
            for schedule in runtime.db.list_schedules()
        ]
        _service_log.info(
            "Call Baxter runtime setup succeeded: mode=daemon config=%s plugins=%d rules=%d schedules=%s",
            runtime.state.config.config_path or str(Path(config_file).resolve()),
            len(runtime.list_plugins()),
            len(runtime.list_rules()),
            configured_schedules,
        )
        _service_log.info(
            "Background scheduler setup state: enabled=%s requested=%s writer=%s tick_seconds=%s",
            scheduler_enabled,
            scheduler_requested,
            scheduler_writer,
            scheduler_tick_seconds,
        )
        if scheduler_enabled:
            service_tasks.append(
                asyncio.create_task(
                    _run_schedule_loop(
                        runtime,
                        interval_seconds=scheduler_tick_seconds,
                        stop_event=stop_event,
                    ),
                    name="call-baxter-schedule-runner",
                )
            )
            _service_log.info("Background scheduler setup succeeded")
            if not any(item["enabled"] for item in configured_schedules):
                _service_log.warning("Background scheduler enabled but no schedules are enabled")
        elif scheduler_writer == "rust":
            _service_log.info(
                "Background scheduler delegated to Rust by CALL_BAXTER_SCHEDULER_WRITER=rust"
            )
        else:
            _service_log.warning(
                "Background scheduler setup disabled by CALL_BAXTER_SCHEDULER_ENABLED"
            )

        _service_log.info(
            "Automatic config reload setup state: enabled=%s interval_seconds=%s config=%s",
            config_reload_enabled,
            config_reload_seconds,
            Path(config_file).resolve(),
        )
        if config_reload_enabled:
            service_tasks.append(
                asyncio.create_task(
                    _run_config_reload_loop(
                        runtime,
                        config_path=Path(config_file).resolve(),
                        interval_seconds=config_reload_seconds,
                        stop_event=stop_event,
                    ),
                    name="call-baxter-config-reloader",
                )
            )
            _service_log.info("Automatic config reload setup succeeded")
        else:
            _service_log.warning(
                "Automatic config reload setup disabled by CALL_BAXTER_CONFIG_RELOAD_ENABLED"
            )
        app.state.service_stop_event = stop_event
        app.state.service_tasks = service_tasks
        try:
            yield
        finally:
            stop_event.set()
            for task in tuple(app.state.ingress_tasks):
                if task.done():
                    continue
                try:
                    await asyncio.wait_for(task, timeout=5.0)
                except TimeoutError:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            for task in service_tasks:
                try:
                    await asyncio.wait_for(task, timeout=5.0)
                except TimeoutError:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

    app = FastAPI(
        title="Call Baxter Daemon",
        version="0.8.2",  # kept in sync with pyproject.toml
        description="Event-driven runtime with plugin system and rule engine",
        lifespan=lifespan,
    )
    app.state.runtime = runtime
    app.state.ingress_receipts = {}
    app.state.ingress_tasks = set()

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

    def policy_read() -> PolicyReadService:
        runtime = rt()
        return PolicyReadService(runtime.db, runtime.state, runtime.rules)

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

    @app.get("/v1/config", tags=["Health"])
    def get_config() -> dict[str, Any]:
        """Return the active effective config with secret-like values redacted."""
        return operator_config_view(rt().state.config)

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
    # Policy audit and simulation
    # ============================================================================

    @app.get("/v1/policy/outcomes", tags=["Policy"])
    def get_policy_outcomes(
        event_ref: str | None = None,
        rule_id: str | None = None,
        outcome: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        """List bounded policy outcomes and bounded linked actions per event."""
        return policy_read().list_outcomes(
            event_ref=event_ref,
            rule_id=rule_id,
            outcome=outcome,
            limit=limit,
        )

    @app.post("/v1/policy/events/{event_ref}/simulate", tags=["Policy"])
    def post_policy_simulation(event_ref: str) -> dict[str, Any]:
        """Simulate one persisted event against current policy without side effects."""
        try:
            return policy_read().simulate_event(event_ref).model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/v1/policy/events/{event_ref}/replay", tags=["Policy"])
    def post_policy_replay(event_ref: str) -> dict[str, Any]:
        """Replay recorded policy evidence without executing actions or mutating state."""
        try:
            return policy_read().replay_event(event_ref).model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get(
        "/v1/policy/events/{event_ref}/action-replay-eligibility",
        tags=["Policy"],
    )
    def get_action_replay_eligibility(
        event_ref: str,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        """Explain bounded replay eligibility without executing or mutating actions."""
        try:
            return policy_read().action_replay_eligibility(event_ref, limit=limit).model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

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

    @app.get("/v1/ingress/runs", tags=["Ingress"])
    def get_ingress_runs(
        ingress_name: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        """List recorded ingress runs."""
        return {
            "items": rt().list_ingress_runs(
                ingress_name=ingress_name,
                limit=limit,
            )
        }

    @app.post("/v1/ingress/runs/{ingress_ref:path}/reingest", tags=["Ingress"])
    def post_ingress_reingest(ingress_ref: str) -> Any:
        """Re-run a recorded ingress payload through its original ingress point."""
        try:
            return rt().reingest_ingress(ingress_ref).model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/ingress/{name:path}", tags=["Ingress"])
    async def post_ingress(
        name: str,
        body: dict[str, Any] = Body(...),
        authorization: str | None = Header(default=None, alias="Authorization"),
        async_mode: bool = Query(default=False, alias="async"),
    ) -> Any:
        """Run an ingress synchronously by default, or return an async receipt."""
        try:
            _require_ingress_auth(authorization, ingress_token)
            runtime_app = rt()
            if not _ingress_exists(runtime_app, name):
                raise KeyError(f"unknown ingress: {name}")
            payload = _unwrap_ingress_body(body)
            if not async_mode:
                return await _process_ingress(runtime_app, name=name, payload=payload)

            receipts = app.state.ingress_receipts
            _trim_receipts(receipts)
            receipt_ref = f"ing:{uuid4().hex}"
            receipts[receipt_ref] = {
                "ref": receipt_ref,
                "ingress_name": name,
                "status": "accepted",
                "accepted_at": datetime.now(timezone.utc).isoformat(),
            }
            task = asyncio.create_task(
                _process_ingress(
                    runtime_app,
                    name=name,
                    payload=payload,
                    receipt_ref=receipt_ref,
                    receipts=receipts,
                ),
                name=f"call-baxter-ingress-{receipt_ref}",
            )
            app.state.ingress_tasks.add(task)
            task.add_done_callback(app.state.ingress_tasks.discard)
            task.add_done_callback(lambda completed: completed.exception() if not completed.cancelled() else None)
            return {"accepted": True, "ref": receipt_ref, "status": "accepted"}
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/webhooks/{name:path}", tags=["Ingress"])
    async def post_webhook(
        name: str,
        body: dict[str, Any] = Body(...),
        authorization: str | None = Header(default=None, alias="Authorization"),
        telegram_secret: str | None = Header(
            default=None,
            alias="X-Telegram-Bot-Api-Secret-Token",
        ),
        async_mode: bool = Query(default=True, alias="async"),
    ) -> Any:
        """Handle webhook calls asynchronously by default."""
        try:
            if telegram_secret is not None and ingress_token is not None:
                if not hmac.compare_digest(telegram_secret, ingress_token):
                    raise HTTPException(status_code=403, detail="Invalid token")
            else:
                _require_ingress_auth(authorization, ingress_token)
            runtime_app = rt()
            if not _ingress_exists(runtime_app, name):
                raise KeyError(f"unknown ingress: {name}")
            payload = _unwrap_ingress_body(body)
            if not async_mode:
                return await _process_ingress(runtime_app, name=name, payload=payload)

            receipts = app.state.ingress_receipts
            _trim_receipts(receipts)
            receipt_ref = f"ing:{uuid4().hex}"
            receipts[receipt_ref] = {
                "ref": receipt_ref,
                "ingress_name": name,
                "status": "accepted",
                "accepted_at": datetime.now(timezone.utc).isoformat(),
            }
            task = asyncio.create_task(
                _process_ingress(
                    runtime_app,
                    name=name,
                    payload=payload,
                    receipt_ref=receipt_ref,
                    receipts=receipts,
                ),
                name=f"call-baxter-webhook-{receipt_ref}",
            )
            app.state.ingress_tasks.add(task)
            task.add_done_callback(app.state.ingress_tasks.discard)
            task.add_done_callback(lambda completed: completed.exception() if not completed.cancelled() else None)
            return {"accepted": True, "ref": receipt_ref, "status": "accepted"}
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/v1/ingress/results/{receipt_ref}", tags=["Ingress"])
    def get_ingress_result(receipt_ref: str) -> dict[str, Any]:
        """Return the current state of an asynchronous ingress receipt."""
        receipt = app.state.ingress_receipts.get(receipt_ref)
        if receipt is None:
            raise HTTPException(status_code=404, detail=f"unknown ingress receipt: {receipt_ref}")
        return dict(receipt)

    # ============================================================================
    # Rust scheduler bridge
    # ============================================================================

    @app.get("/v1/runtime/scheduler-config", tags=["Runtime"])
    def get_runtime_scheduler_config() -> dict[str, Any]:
        """Expose the validated in-memory scheduler projection without mutating SQLite."""
        runtime = rt()
        return {
            "schema": "call-baxter-scheduler-projection/1",
            "scheduler_writer": runtime.schedules.writer_mode,
            "cutover_ack": runtime.schedules.cutover_ack,
            "schedules": [
                schedule.model_dump(mode="json") for schedule in runtime.config.schedules
            ],
            "retention": runtime.config.retention.model_dump(mode="json"),
        }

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
        runtime = rt()
        if not runtime.schedules.python_writer_enabled:
            raise HTTPException(
                status_code=409,
                detail="scheduler durable writes are delegated to Rust",
            )
        return {"items": runtime.sync_schedules()}

    @app.post("/v1/schedules/run-due", tags=["Schedules"])
    def post_schedule_run_due() -> dict[str, Any]:
        """Run all schedules that are currently due."""
        runtime = rt()
        if not runtime.schedules.python_writer_enabled:
            raise HTTPException(
                status_code=409,
                detail="scheduler durable writes are delegated to Rust",
            )
        return {"items": runtime.run_due_schedules()}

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

    config_file: str = Field(
        description=(
            "Path to YAML configuration; string values support ${VAR} and "
            "${VAR:-default} expansion"
        )
    )
    database_url: str | None = Field(default=None, description="Override database URL")
    host: str = Field(default="127.0.0.1", description="Host to bind the HTTP server to")
    port: int = Field(default=8943, description="Port to bind the HTTP server to")
    uds: str | None = Field(
        default=None,
        description="Bind the daemon HTTP server to a Unix domain socket path (overrides host/port)",
    )

    def cli_cmd(self) -> None:
        """Start the daemon HTTP server."""
        _install_health_access_filter()
        try:
            app = create_app(self.config_file, self.database_url)
        except Exception:
            logging.basicConfig(level=logging.INFO)
            _service_log.exception(
                "Call Baxter runtime setup failed: config=%s database=%s",
                self.config_file,
                self.database_url or "config-default",
            )
            raise
        uvicorn_kwargs = _uvicorn_kwargs(host=self.host, port=self.port, uds=self.uds)
        uvicorn.run(app, **uvicorn_kwargs)


def main(argv: list[str] | None = None) -> None:
    """Main entry point for the Call Baxter daemon."""
    CliApp.run(DaemonSettings, cli_args=argv)
