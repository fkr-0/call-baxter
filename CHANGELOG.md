# Changelog

All notable changes to the coordinated Call Baxter release are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the coordinated Python packages use the same release version.


## [Unreleased]

## [0.8.2] - 2026-09-09

### Fixed

- Restored Telegram-to-WordPress video and media uploads when Telegram omits `file_name`. The
  WordPress bridge now preserves an explicit Telegram filename, otherwise derives a safe basename
  and extension from Telegram `getFile`, appends the source-message Unix timestamp, and falls back
  to the declared MIME type when the remote path has no usable suffix. This avoids mismatched
  uploads such as `video.bin` with `video/mp4` and adds regression coverage for the actual
  `Content-Disposition` and `Content-Type` sent to WordPress.

### Changed

- Added read-only Rust store compatibility plus scoped production scheduler cutover admission and
  hardening, while preserving the Python runtime as the durable authority until cutover checks pass.
- Tagged releases now build and attach Rust Baxter runtime/parity binaries for Linux, macOS, and
  Windows alongside the coordinated Python package artifacts.
- Re-synchronized the coordinated Python package metadata at `0.8.2`. The historical `v0.8.1` tag
  was created on a divergent release commit without advancing the four package manifests from
  `0.8.0`; `v0.8.2` is the next coordinated mainline release and restores tag/version agreement.

## [0.8.1] - 2026-09-04

### Added

- Extended the Telegram plugin remote action catalog with photo/document sending, message
  reactions, deletion, pinning, and unpinning, together with fake-API and replay-contract coverage.

### Changed

- Hardened WordPress slug lookup fallback behavior across REST status/context differences and
  removed caller-supplied slug handling from the create-post action.
- Hardened the social-plugin validation surface with installed entry-point signature checks,
  duplicate/stale-source guards, media-only and real media-group flush coverage, and explicit
  provider rate-limit/error propagation tests.
- Added narrow WordPress response-shape tests to keep the coverage ratchet green after the current
  WordPress client/tooling changes.

### Documentation

- Reorganized the documentation around Call Baxter's generic signal → rule → action architecture,
  separating core runtime concepts, interface plugins, deployment, and recipes instead of treating
  package boundaries or Telegram as the primary mental model.
- Documented arbitrary/custom action execution contracts, replay-eligibility evidence,
  idempotency/authorization boundaries, recursive `on_success`/`on_error` failure propagation, and
  plugin-author guidance for `expects`/`yields` plus replay safety.
- Expanded `cb-social-plugin` documentation with its shared mirror/state/media architecture,
  provider-specific Bluesky/Mastodon/X API contracts and limitations, and practical all-provider,
  hashtag, media-group, edit, and required-media rule examples.

## [0.8.0] - 2026-09-04

### Added

- Added the `cb-social-plugin` distribution with separate `bluesky`, `mastodon`, and `x`
  Call Baxter plugin entry points. Providers expose native create/update/delete/media actions where
  supported plus a Telegram `mirror_telegram_message` action and due-media-group flush action sharing durable source
  mappings, hashtag filtering, dry-run behavior, and Telegram image acquisition with the WordPress
  bridge convention.
- Bluesky mirrors use deterministic AT Protocol record keys and `putRecord` upserts, Mastodon
  mirrors use deterministic create idempotency keys plus native status edits, and X keeps its
  existing `ignore` edit default and `replace` compatibility while adding opt-in native
  `edit_options.previous_post_id` edits. With persistent mirror state, X uses durable in-flight
  receipts plus fail-closed timeline reconciliation to avoid blindly duplicating an ambiguous
  create/edit commit; stateless compatibility retains the documented crash-window limitation.

### Documentation

- Added dedicated Bluesky, Mastodon, and X reference pages covering authentication, native actions,
  Telegram mirroring, media behavior, edit/idempotency boundaries, and operational limitations.

### Known limitations

- The first social-media mirror slice intentionally supports images only. Video/GIF processing is
  provider-specific and remains out of scope for this alpha-quality minor release.
- Provider HTTP behavior is covered with deterministic mocked transports in the repository test
  suite; live production-account credential smokes are deployment-specific and are not part of the
  repository release gate.

## [0.7.8] - 2026-09-04

### Changed

- Replaced the monolithic Pydantic-settings-generated `cb` command model with a thin standard
  `argparse` shell and focused command modules. Bare `cb` and incomplete command groups now show
  useful help, required local configuration is reported as one actionable CLI error, remote daemon
  mode no longer requires a dummy local config path, and runtime/config/plugin failures no longer
  spill Pydantic validation dumps or Python tracebacks at the operator boundary.
- Added concise positional forms for event publication, action execution, ingress invocation, and
  poller runs while retaining the previous flag spellings for compatibility. Telegram-specific
  event reingestion now lives under `cb telegram reingest`; the previous
  `cb events reingest-telegram` command remains as a compatibility alias implemented by the
  Telegram CLI extension rather than generic event code.
- Added `cb config show` and authenticated `GET /v1/config` operator introspection for the active
  effective runtime configuration. The view includes the resolved config path and expanded values
  while recursively redacting secret-like fields; daemon startup now also logs the selected config
  path without dumping credentials.

## [0.7.7] - 2026-09-04

### Added

- Added the built-in `call_baxter.plugins.file_out` helper with a `file.out` action for
  bounded UTF-8 `write`/`append` output beneath an explicitly configured base directory.
  Relative-path confinement, configurable payload limits, optional parent creation, and an
  explicit local non-idempotent replay-safety contract keep filesystem output fail-closed.
- Added a schema-v9 durable ingress-run ledger with stable `ing:*` references, original
  payload/result/error capture, list/detail plumbing, and reingest of a stored payload through
  its original ingress. The daemon, local/HTTP clients, and CLI expose ingress-run listing and
  reingest, while Telegram events can also be reintroduced from their stored `raw_update`.
- Added richer `tg status` operator output covering update-type counts, active chats, the latest
  update, polling history, database location, and compact relative-time rendering.
- Added Docker channel-post/new-edit mirror rules and an in-container `cb` wrapper preconfigured
  for the mounted Call Baxter config, state database, and Unix-socket daemon.

### Changed

- Made the complete Docker WordPress example accept an empty required hashtag by default and
  propagate optional comma-separated fallback category/tag term IDs. WordPress taxonomy parsing
  now accepts CSV numeric IDs and rejects taxonomy names with an actionable error instead of
  failing later during integer conversion.
- Expanded runtime diagnostics for ingress, event normalization, and action completion so
  no-event Telegram updates and action result/reason information remain visible to operators.

### Documentation

- Documented durable ingress/reingest APIs, the container `cb` workflow, WordPress taxonomy ID
  discovery/configuration, and the bounded `file.out` plugin contract.

## [0.7.6] - 2026-08-30

### Fixed

- Corrected the stale `0.7.4` editable-package metadata that remained in the `v0.7.5`
  Call Baxter lockfile, so isolated CI runners accept the coordinated `0.7.6` dependency
  graph with `uv lock --check`.
- Made the minimal Docker smoke cleanup remove UID-10001-owned temporary XDG/data state
  from inside the container before deleting the host fixture, including rootless Docker hosts.
- Replaced the parallel-rule contract's runner-speed cutoff with a barrier-based concurrency
  proof, avoiding false failures on loaded CI runners while still failing serial execution.

## [0.7.5] - 2026-08-30

### Added

- Added reusable Telegram operator interaction actions for deterministic decisions,
  auditable approve/reject confirmations, and compact progress trackers that can be
  updated in place; structured callback metadata is normalized for rule matching and
  replay without requiring YAML rules to hand-build inline-keyboard JSON.
- Added deterministic rule priority with lexical rule-id tie-breaking, mutually exclusive
  conflict groups, durable event-attribute keyed fixed-window rate limits, reusable strict
  rule variables with exact-type substitutions, and durable policy-outcome audit records.
- Added durable event-to-action provenance for rule-triggered top-level and follow-up actions,
  canonical SHA-256 rule-set fingerprints, bounded policy-outcome/event/action audit queries,
  and read-only persisted-event simulation against the currently loaded rule set. Simulation
  reuses the live policy evaluator but never executes actions, records policy outcomes, or
  mutates rate-limit buckets; matching fingerprints still do not make it historical replay
  because historical rate-limit bucket state is not versioned. Legacy decisions retain unknown
  rule-set provenance, changed fingerprints are labeled current-policy simulations, and action
  replay remains intentionally unavailable until idempotency and authorization provenance can
  make it safe.
- Added schema-v6 historical policy evidence for newly recorded decisions: exact nullable
  selected-rule and action-chain attribution, including stable configured chain ordinals so
  exact-rule audit order is independent of parallel insertion timing, plus an explicit
  policy-evaluator version and durable
  pre-decision fixed-window rate-limit inputs. The authenticated policy read service, daemon,
  client, and CLI can now replay eligible persisted policy decisions with the shared evaluator
  independently of the mutable live limiter bucket and compare recorded versus recomputed
  outcomes. Replay fails closed for changed rule fingerprints, legacy/unknown or unsupported
  evaluator provenance, and incomplete decision evidence. Current-policy simulation remains a
  separately classified read-only operation, legacy rows keep NULL provenance, and action
  execution replay remains absent because durable idempotency keys, authorization snapshots,
  and executor-specific side-effect/retry guarantees are not recorded.
- Added schema-v7 action-execution safety provenance and read-only replay-eligibility
  evidence for newly executed rule-selected actions. Each attributed action now snapshots the
  versioned executor replay-safety contract and the recorded rule-policy authorization context;
  manual, legacy, and otherwise unattributable rows intentionally retain NULL provenance. Built-in
  executor capabilities are explicit and fail closed: only side-effect-free `log.write` currently
  satisfies replay prerequisites without an idempotency key, while Telegram, CalDAV, Docker, MQTT,
  configurable HTTP/zrok/sonic-byte, and other runtime-authorized or non-idempotent contracts remain
  ineligible unless their executor can prove durable authorization/idempotency guarantees. The
  authenticated bounded policy read service, daemon, client, and CLI expose deterministic
  zero-write eligibility explanations without executing actions, contacting plugins, or changing
  historical policy replay semantics; no action execution replay endpoint was added.
- Hardened schema-v7 replay-eligibility evidence against malformed/unsupported provenance,
  executor-contract and action-chain drift, action-kind tampering, atomic registry reloads, and
  retention-orphaned follow-up rows. Runtime-authorized Telegram mutations can now snapshot and
  revalidate the non-secret bot account id derived from an actual configured Bot API token without
  persisting token material; factory-backed or otherwise unprovable executor identities remain
  unknown. No current side-effecting built-in gained replay eligibility: Telegram, CalDAV, Docker,
  MQTT, configurable HTTP/zrok, and Sonic operations still lack an executor-enforced durable replay
  idempotency key (or remain otherwise unknown/non-idempotent), while `log.write` keeps its existing
  pure/read-only eligibility. Replay analysis remains zero-write and no replay execution endpoint
  was added.

### Changed

- Made `docker/.env` and `infra/.env` the authoritative operator runtime environments for
  Call Baxter Compose services, while keeping HOME, XDG state, and the Telegram projection
  database fixed beneath the writable `/srv/data` volume on an otherwise read-only root filesystem.
- Removed project-specific private integration code, deployment assets, tests, documentation,
  and CI hooks from the published repository while retaining the generic plugin/runtime surfaces.

### Fixed

- Made daemon startup and background facilities report explicit enabled/disabled setup state,
  schedule success/failure, and config-reload outcomes; successful health-probe access lines are
  suppressed without hiding health failures or other HTTP logs.
- Fixed Telegram polling configuration precedence so a true `TELEGRAM_POLL_ENABLED` value from
  the deployment `.env` reaches the runtime even when Compose is invoked from the repository root.
- Fixed container CLI state paths so `tg` can write user/XDG state and uses `/srv/data/tg.db`
  instead of attempting to create state beneath the read-only `/srv/.local` tree.
- Fixed coordinated CI/release verification by updating stale release-document wheel names,
  making package build output directories explicit, and keeping fake tutorial credentials outside
  the repository secret-scanner's real-token shape.


- Phase-8 adversarial verification now rejects duplicate top-level action chains that claim the
  same configured `rule_action_index`; duplicated otherwise-valid `log.write` evidence can no
  longer manufacture multiple eligible chains for one selected rule action. This remains an
  analysis-only fail-closed check and does not add action replay execution.
- Added schema-v8 action-evidence fingerprints for newly finished attributed actions. The
  versioned unkeyed SHA-256 digest canonically covers the persisted event envelope and replay
  provenance, the exact selected policy decision/input, and the action ref/lineage/kind, rendered
  subject/args, execution provenance, status, complete result, and error. Replay eligibility now
  fails closed when a recorded fingerprint no longer matches, including terminal result-output
  corruption and retention-induced lineage drift. Migrated schema-v7 attributed rows receive an
  explicit legacy-unbound version marker while their digest remains NULL, so migration classifies
  the missing integrity evidence without inventing it or changing Phase-7 read-only eligibility.
  This fingerprint detects accidental/corrupt drift only: a database writer capable of rewriting
  history can recompute an unkeyed digest, so it is not cryptographic tamper resistance or an
  execution authorization. No action replay execution endpoint was added.
- Replay eligibility now also snapshots a process-local monotonic RuntimeState revision before
  analysis and revalidates it after historical replay and after action-evidence inspection. Any
  committed reload during the analysis therefore fails closed even when rule fingerprints,
  executor contracts, and authorization identities are unchanged but an executor closure, plugin
  configuration, or backend authority was replaced. The revision is deliberately non-durable and
  proves nothing across process restart or after the eligibility response; any future execution
  design would still require fresh action/database/runtime/authorization/idempotency proof at the
  actual execution boundary. No replay execution endpoint was added.

## [0.7.4] - 2026-08-22

### Added

- Added operator-focused `tg chat stats`, `tg callback audit`, and `tg export`
  commands for response-time/activity analytics, callback-to-source audit trails,
  and chronological Markdown conversation/thread exports from the projection DB.

### Fixed

- Restored structured Telegram `reply_markup` validation and object payload handling,
  added `telegram.edit_message_text`, and preserved existing inline keyboards when an
  edit does not explicitly replace `reply_markup`.
- Made stale or unknown callback-query acknowledgements idempotent while continuing to
  surface unrelated Telegram API failures, with focused fake-API and regression coverage.

- Made the infrastructure verification gate independent of ambient PyYAML installs,
  so a clean GitHub runner validates the rendered Compose model successfully.
- Required the tag-triggered release workflow to pass the complete release gate before
  building or publishing artifacts, preventing releases from succeeding while CI fails.
- Propagated failures from success/error follow-up actions through the action chain and
  enabled nested follow-up chains to execute with their immediate parent result context.
- Enforced Telegram's message and callback-answer text limits in the API client before
  network dispatch, with regression coverage for primitive successful API results.
- Updated GitHub Actions to current Node 24-based releases and enabled the repository's
  GitHub Actions Pages source so documentation builds can deploy instead of failing setup.
- Made release publishing idempotent and added a `SHA256SUMS` asset for every wheel and
  source archive, allowing safe workflow reruns and offline artifact verification.
- Added the verified combined documentation PDF to release assets and its checksum to
  the same integrity manifest as the Python distributions.

### Release lineage

- The coordinated version namespace already contains `v0.7.3` at commit `fc9e71a` on a
  divergent release/origin lineage. There is no `v0.7.2` tag, so this local-main release
  advances its previous `0.7.1` package metadata directly to `0.7.4` rather than reusing
  an existing published version.

## [0.7.3] - 2026-07-19

### Added

- Added structured Telegram `reply_markup` support.
- Added clean-environment wheel installation checks plus a coordinated release gate
  that smoke-tests the shipped public container configuration over Unix sockets.

### Fixed

- Made exact missing optional templates resolve to `None` and omitted unavailable
  optional Telegram callback attributes instead of persisting placeholder values.
- Aligned compatibility-plugin `datetime` validation with the native ISO timestamp
  contract instead of accepting arbitrary strings.
- Made the `.venv-e2e` ignore invariant work in fresh and isolated worktrees where
  the ignored directory has not yet been created.
- Declared `pytest-cov` in the WordPress plugin's development dependencies so the
  coverage gate works in a clean checkout instead of relying on ambient packages.

### Documentation

- Updated the TGEX migration guide and coordinated installation examples for 0.7.3.

## [0.7.1] - 2026-07-19

### Added

- Added the built-in `call_baxter.plugins.sonic_byte` integration with structured
  inspect, constrained WAV rendering, and detached or synchronous playback
  actions for the external `sonic-byte-codec` script.
- Added a release-gated operational acceptance suite mapping every `TODO.yml` item
  to a concrete pytest regression test, including real Unix-socket daemon coverage.

### Fixed

- Kept active asynchronous ingress receipts from being evicted while work is still
  accepted or processing under high request volume.
- Added event source/kind and matched rule identifiers to ingress completion logs.
- Made daemon CLI requests fail on HTTP errors and added authenticated UDS health
  checks through `CALL_BAXTER_API_KEY` or `--daemon-api-key`.

### Documentation

- Documented the implementation and end-to-end evidence for all eight operational
  TODO items and added validation metadata directly to `TODO.yml`.

## [0.7.0] - 2026-07-19

### Added

- Added asynchronous webhook acknowledgements with process-local receipt tracking,
  configurable sync/async ingress modes, and completion/failure diagnostics.
- Added validated automatic configuration reloads for changed mounted YAML files.

### Fixed

- Moved blocking ingress execution off the ASGI event loop while preserving the
  synchronous event-publication contract.
- Added startup warnings for Telegram polling schedules without offset persistence.
- Corrected absolute `sqlite:///...` database URL handling and rejected ambiguous
  SQLite URL spellings.
- Documented YAML environment expansion and UDS-aware CLI health checks.

## [0.6.1] - 2026-07-18

### Added

- Added renewable execution-lease heartbeats for Call Baxter schedules and native Telegram polling schedules, including explicit lease-loss reporting.
- Added a WordPress publication-media ledger and `wordpress.cleanup_orphan_media` reconciliation action for interrupted create attempts.
- Added two-phase Telegram media preparation with atomic projection commits and rollback cleanup for local files.

### Documentation

- Added a hands-on Docker Compose tutorial for a real Telegram-to-WordPress deployment, starting with long polling and progressing to a verified HTTPS webhook cutover.
- Added concrete WordPress setup, application-password, REST verification, persistence inspection, media-group, backup, upgrade, and troubleshooting procedures.
- Clarified that `infra/` is the minimal runtime/Caddy stack while `docker/` is the complete WordPress example.
- Modernized the Material for MkDocs configuration with explicit search, light/dark palettes, improved navigation, stricter link validation, local-font privacy, and expanded Markdown extension support.
- Added a pinned `uv` documentation environment and reproducible HTML, local-preview, and combined A4 PDF build commands.
- Added CI and Pages publication of `call-baxter-documentation.pdf` as both a workflow artifact and a site asset.

### Fixed

- Enabled the Telegram polling schedule in the complete Docker example so the documented no-domain first-run path actually receives updates.
- Removed the duplicate media-group staging rule; the normal mirror action already stages messages carrying `media_group_id`.
- Made Caddy an explicit `webhook` Compose profile so polling mode does not require placeholder public-domain configuration.
- Finalized failed runtime actions as errors and preserved `on_error` execution instead of leaving executor crashes permanently marked as running.
- Prevented malformed Telegram updates and failing poll hooks from pinning the polling offset and starving later updates; failed updates are now quarantined with diagnostics.
- Extended Telegram HTTP timeouts beyond configured long-poll durations, hardened downloaded media filenames against path traversal, and enabled WAL, busy timeouts, foreign-key enforcement, and rollback in the projection database.
- Improved WordPress REST fallback for installations where pretty `/wp-json` routes return HTML 404/405 responses, accepted structured `+json` media types, and closed temporary Telegram HTTP clients after media mirroring.
- Accepted HTTP bearer authentication schemes case-insensitively as required by standard authorization parsing.
- Made Telegram-to-WordPress publication crash-recoverable with deterministic idempotency slugs, database leases, remote-post reconciliation, atomic mapping completion, and concurrent-delivery suppression.
- Kept staged media groups after dry-run flushes and shortened publication-state transactions so remote WordPress requests no longer hold SQLite transactions open.
- Made daemon reload reread and validate the configuration file, reject malformed or duplicate rule sets without replacing active state, atomically reconcile schedules, and disable schedules removed from configuration.
- Added cross-process schedule execution leases so background ticks, manual `run-due` calls, and multiple daemon replicas cannot execute the same due poller concurrently.
- Made ingress and poller publication failures propagate instead of being returned as successful `error:` references, aligned rule dry-run wildcard matching with runtime matching, and made `parallel` plus `stop_on_error` honor stop semantics.
- Assigned event, action, and Telegram poll-run references in the same transaction as their inserts, removing crash windows that could leave permanent `pending` audit rows.
- Rejected duplicate plugin contracts and configured plugin modules without a callable `register()` instead of silently overwriting or ignoring runtime capabilities.
- Protected the read-only daemon console with the configured admin API key, made TGEX and Telegram daemon bearer parsing case-insensitive, and required a bot token when live status is explicitly requested.
- Preserved exact `None` values in action templates, applied shell-compatible `${VAR:-default}` expansion for empty variables, and rejected empty or non-positive runtime configuration identifiers and intervals.
- Added an independent database lease for the `tg-agent-cli` polling scheduler, strict polling hook and bounds validation, stale-lease recovery, and schedule-update rescheduling.
- Reused and closed daemon-lifetime Telegram HTTP clients, closed temporary Telegram plugin clients after polling/actions/projection, and bounded all browse-query limits at the HTTP and service layers.
- Propagated parallel action contract failures instead of silently dropping them while reporting the event as successful.
- Prevented delayed original Telegram messages from overwriting newer edited projection rows, entities, or media.
- Serialized WordPress post edits, tracked Telegram source versions, and skipped stale sequential or concurrent edits so older updates cannot roll back newer published content.
- Released WordPress publication leases when remote recovery lookup itself fails, allowing immediate retry instead of waiting for lease expiry.
- Serialized WordPress state-schema initialization and retried WAL activation across processes, preventing concurrent first-use actions from failing with `database is locked`.
- Renewed long-running schedule leases in the background so work cannot be reclaimed merely because it exceeds the initial lease duration.
- Reconciled tracked WordPress uploads after interrupted post creation, retaining media when the deterministic post exists and deleting proven-unattached media before retry.
- Made Telegram message, entity, callback, reaction, and media projection writes atomically visible after remote media preparation, with deterministic file paths and obsolete-file cleanup.
- Serialized and retried WAL setup for all SQLite stores while removing journal-mode changes from ordinary connections.
- Fenced schedule completion on both owner identity and an unexpired lease, and prevented lease-losing workers from changing shared scheduler backoff state.
- Scheduled the next native Telegram poll relative to actual completion time, preventing long polls from creating immediate catch-up loops.
- Added renewable WordPress publication heartbeats, expiry-aware remote-effect recording, owner-fenced mapping completion, and a non-stealable `remote_created` recovery state.
- Excluded live WordPress publications from orphan cleanup and required cleanup workers to claim and renew publication ownership before querying or deleting remote media.
- Made Telegram rollback cleanup reference- and inode-aware so one worker cannot delete a deterministic media file committed or replaced by another worker.
- Made local media housekeeping conservative and best-effort when database reference checks or filesystem cleanup fail after a successful projection commit.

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

[0.6.1]: https://github.com/fkr-0/call-baxter/releases/tag/v0.6.1
[0.7.0]: https://github.com/fkr-0/call-baxter/releases/tag/v0.7.0
[0.7.1]: https://github.com/fkr-0/call-baxter/releases/tag/v0.7.1
[0.7.3]: https://github.com/fkr-0/call-baxter/releases/tag/v0.7.3
[0.7.4]: https://github.com/fkr-0/call-baxter/releases/tag/v0.7.4
[0.7.5]: https://github.com/fkr-0/call-baxter/releases/tag/v0.7.5
[0.7.6]: https://github.com/fkr-0/call-baxter/releases/tag/v0.7.6
[0.7.7]: https://github.com/fkr-0/call-baxter/releases/tag/v0.7.7
[0.7.8]: https://github.com/fkr-0/call-baxter/releases/tag/v0.7.8
[0.8.0]: https://github.com/fkr-0/call-baxter/releases/tag/v0.8.0
[0.8.1]: https://github.com/fkr-0/call-baxter/releases/tag/v0.8.1
[0.8.2]: https://github.com/fkr-0/call-baxter/releases/tag/v0.8.2
