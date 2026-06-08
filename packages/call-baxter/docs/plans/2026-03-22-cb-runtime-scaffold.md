# Callback Runtime Scaffold Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use executing-plans.md (in project knowledge) to implement this plan task-by-task.

**Goal:** Build a generic callback runtime scaffold with daemon, CLI, YAML rules, typed event/action context contracts, plugin loading, schedules, and a Telegram plugin sketch.

**Architecture:** A shared runtime module backs both the CLI and the FastAPI daemon. Plugins register event types, action types, ingress adapters, and pollers. YAML rules are loaded from disk and schedules are mirrored into SQLite.

**Tech Stack:** Python 3.11+, FastAPI, pydantic, pydantic-settings, PyYAML, sqlite3, httpx, pytest.

---

This archive already contains the implemented scaffold, so this file serves as a record of the intended slice order:

1. typed context contract validation
2. registry and explicit plugin loading
3. rules loader
4. runtime publish/execute logic
5. ingress and poller support
6. daemon routes
7. CLI with `pydantic-settings` subcommands
8. Telegram plugin sketch and docs
