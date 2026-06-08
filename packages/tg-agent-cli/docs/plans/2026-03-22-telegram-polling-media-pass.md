# Telegram Polling + Media Pass Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use executing-plans.md (in project knowledge) to implement this plan task-by-task.

**Goal:** Extend the Telegram scaffold beyond core browse commands with polling, schedule persistence, hook registration, and media download policy.

**Architecture:** Keep the backend fixed around one SQLite schema and one service layer. Add media normalization and polling as backend services first, then expose them through both the CLI and the daemon using the same normalized models.

**Tech Stack:** Python 3.11+, FastAPI, SQLite, pydantic, pydantic-settings, httpx, pytest.

---

### Task 1: Media normalization and storage policy

**Files:**
- Modify: `src/tg_agent_cli/ingest/normalize.py`
- Modify: `src/tg_agent_cli/store/schema.sql`
- Create: `src/tg_agent_cli/services/media.py`
- Test: `tests/test_media_policy_and_polling.py`

**Step 1: Write the failing test**
- Assert that ingesting a document update with `MediaPolicy(storage_mode='file')` creates a downloadable media row and writes the file to disk.

**Step 2: Run test to verify it fails**
- Run: `pytest -q tests/test_media_policy_and_polling.py::test_ingest_downloads_media_to_directory_when_policy_requests_files`
- Expected: import or assertion failure because media policy / media query support does not exist yet.

**Step 3: Write minimal implementation**
- Add `tg_message_media` schema.
- Normalize common media types.
- Attempt download when a live API client is available.

**Step 4: Run test to verify it passes**
- Run: `pytest -q tests/test_media_policy_and_polling.py::test_ingest_downloads_media_to_directory_when_policy_requests_files`

### Task 2: Polling schedules and hook registry

**Files:**
- Create: `src/tg_agent_cli/services/polling.py`
- Modify: `src/tg_agent_cli/store/schema.sql`
- Test: `tests/test_media_policy_and_polling.py`

**Step 1: Write the failing test**
- Assert that a due schedule executes one poll batch and emits a named hook with the ingested update refs.

**Step 2: Run test to verify it fails**
- Run: `pytest -q tests/test_media_policy_and_polling.py::test_polling_service_runs_due_schedule_and_notifies_registered_hook`

**Step 3: Write minimal implementation**
- Add `tg_poll_schedules`, `tg_poll_runs`, `HookRegistry`, and `PollingService`.

**Step 4: Run test to verify it passes**
- Run: `pytest -q tests/test_media_policy_and_polling.py::test_polling_service_runs_due_schedule_and_notifies_registered_hook`

### Task 3: CLI and daemon exposure

**Files:**
- Modify: `src/tg_agent_cli/cli/app.py`
- Modify: `src/tg_agent_cli/daemon/app.py`
- Test: `tests/test_media_policy_and_polling.py`
- Test: `tests/test_daemon_extended.py`

**Step 1: Write the failing tests**
- Assert that `callbacks list` and `poll schedules add` exist in the CLI.
- Assert that daemon routes expose callbacks, media, and poll schedules.

**Step 2: Run tests to verify they fail**
- Run: `pytest -q tests/test_media_policy_and_polling.py::test_cli_exposes_media_and_poll_schedule_commands tests/test_daemon_extended.py`

**Step 3: Write minimal implementation**
- Add browse commands for callbacks/media/actions.
- Add polling commands and daemon routes.

**Step 4: Run tests to verify they pass**
- Run: `pytest -q tests/test_media_policy_and_polling.py::test_cli_exposes_media_and_poll_schedule_commands tests/test_daemon_extended.py`

### Task 4: Final verification

**Files:**
- Modify: `README.md`
- Modify: `docs/cli.md`
- Modify: `docs/architecture.md`
- Modify: `docs/schema.md`
- Modify: `docs/daemon-api.md`
- Modify: `examples/pydantic_settings_cli_examples.py`

**Step 1: Run full verification**
- Run: `pytest -q`
- Run: `python -m compileall -q src tests examples`

**Step 2: Confirm command examples**
- Run: `python examples/pydantic_settings_cli_examples.py poll schedules add --name default --interval-seconds 60`

**Step 3: Package**
- Create updated tarball with docs and validation outputs.
