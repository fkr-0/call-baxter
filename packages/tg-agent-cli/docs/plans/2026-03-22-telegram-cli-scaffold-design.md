# Telegram CLI Scaffold Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use executing-plans.md (in project knowledge) to implement this plan task-by-task.

**Goal:** Build a browse-first Telegram bot CLI and daemon scaffold with a normalized SQLite store and shared backend services.

**Architecture:** The CLI and daemon both consume the same services and database layer. Telegram API-specific models stay at the edge, while browse-friendly normalized models power the operator experience.

**Tech Stack:** Python 3.11+, FastAPI, httpx, pydantic, pydantic-settings, SQLite.

---

Implemented in this scaffold instead of left as an abstract plan.
