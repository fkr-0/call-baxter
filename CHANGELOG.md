# Changelog

All notable changes to the coordinated Call Baxter release are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the three Python packages use the same release version.

## [0.6.0] - 2026-07-18

### Added

- TGEX/`telegras2` compatibility launchers through the `telegras` and `telegras2` console scripts.
- Legacy TGEX environment-variable aliases, dynamic webhook path, `/healthz`, and token-protected `/internal/introspection/*` routes backed by Call Baxter and the Telegram projection store.
- Webhook and polling replacement modes, including finite polling with `--stop-after-updates`.
- `telegras2 doctor` for offline or live readiness checks covering credentials, generated configuration, dependencies, persistence, pending legacy history, WordPress, and Telegram API connectivity.
- `telegras2 migrate-history` for idempotently importing legacy TGEX interactions, route executions, and handler executions into the Telegram projection schema.
- Optional Telegram `X-Telegram-Bot-Api-Secret-Token` verification and automatic propagation of the configured secret token when setting the webhook.
- Automatic daemon schedule execution for Telegram polling, heartbeat actions, retention, and WordPress media-group flushing.
- Correct daemon console-entrypoint argument handling so `call-baxterd` starts from container and service-manager command lines instead of printing help and exiting.
- A generated private compatibility configuration and managed rules under `CALL_BAXTER_TGEX_STATE_DIR`.
- A complete TGEX migration, validation, rollback, and native-conversion guide in the Material for MkDocs site.
- Regression coverage for legacy routes, environment translation, schedule execution, WordPress retry behavior, and compatibility filtering.

### Changed

- Coordinated `call-baxter`, `tg-agent-cli`, and `cb-wordpress-plugin` package versions at `0.6.0`.
- WordPress mirroring now honors TGEX-compatible post type, status, default categories/tags/author, chat/channel filters, channel-post-only mode, dry-run mode, and optional featured media.
- Telegram media retrieval is available automatically from the configured bot token; explicit gateway factories remain supported.
- Media download/upload operations retry according to compatibility settings, and exhausted media failures are reported without discarding an otherwise valid text post.
- WordPress `page` posts now use the correct `wp/v2/pages` REST endpoint.
- Telegram projection route/handler audit tables are now prefixed (`tg_route_executions` and `tg_handler_executions`) to avoid colliding with the different TGEX legacy schemas. Existing pre-0.5 projection tables are renamed only when their columns prove that they belong to `tg-agent-cli`.
- Legacy introspection route and handler views merge imported TGEX audit history with current Call Baxter runtime activity.
- The legacy nested `tgex/` repository is excluded from release artifacts and repository-hygiene checks while remaining available locally as a migration reference.

### Compatibility notes

- Existing TGEX SQLite files may be retained. Historical interactions and route/handler audit rows can be previewed and imported with `telegras2 migrate-history`; migration is explicit rather than automatic during service startup.
- TGEX custom Python plugins use a different registration/runtime ABI. Configured `PLUGINS`/`BOT_PLUGINS` entries produce a warning and must be ported to Call Baxter plugins and/or YAML rules before the old service is retired.
- Legacy route-execution and handler-statistics endpoints include imported TGEX audit rows and current Call Baxter activity. TGEX-only runtime fields that were never persisted still cannot be reconstructed.
- TGEX compatibility mode currently supports SQLite persistence URLs and paths; non-SQLite legacy databases require a dedicated migration.

[0.6.0]: https://github.com/fkr-0/call-baxter/releases/tag/v0.6.0
