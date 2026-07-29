# Serve Web UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Start a LAN-accessible benchmark dashboard with `lmcat serve start`, show scheduler and web health through both status commands, and stop both through `lmcat serve stop`.

**Architecture:** The existing detached serve worker remains the owned process. Scheduler mode starts Uvicorn in a background thread and the daily service in the main thread. On stop, the web server remains available until the in-progress daily cycle ends, then the worker stops it and clears its serve state. The dashboard uses FastAPI plus dependency-free HTML, CSS, and JavaScript to query the existing SQLite database.

**Tech Stack:** Python 3.10, FastAPI, Uvicorn, existing httpx, SQLite, vanilla HTML/CSS/JavaScript.

---

### Task 1: Configure the web endpoint

**Files:** `pyproject.toml`, `uv.lock`, `src/lmcat/config.py`, `tests/test_config.py`

- [x] Write failing tests asserting `load_config(initialize_home(tmp_path)).serve.web_host == "0.0.0.0"` and `.web_port == 8999`, backward-compatible defaults for missing fields, and a `ConfigError` for ports outside `1..65535`.
- [x] Run `uv run pytest tests/test_config.py -q`; confirm failure from the missing fields.
- [x] Add FastAPI/Uvicorn dependencies, add `web_host` and `web_port` to the `ServeConfig` dataclass, parser, validators, and `DEFAULT_CONFIG`; run `uv lock`.
- [x] Run `uv run pytest tests/test_config.py -q`; expect PASS.
- [x] Commit with `git commit -m "feat: configure serve web endpoint"`.

### Task 2: Query data and serve the dashboard

**Files:** `src/lmcat/results.py`, `src/lmcat/web.py`, `tests/test_results.py`, `tests/test_web.py`

- [x] Write failing tests for parameter-bound `list_runs` filters (`benchmark`, `model`, `status`, `source_commit`, date range), `GET /healthz`, filtered `GET /api/runs`, and the dashboard root response.
- [x] Run `uv run pytest tests/test_results.py tests/test_web.py -q`; confirm failure because the filters and `create_app` do not exist.
- [x] Extend `list_runs` using SQL predicates only from the fixed filter fields and bound values. Implement `create_app` with `GET /healthz`, `GET /api/runs`, `GET /api/filters`, and `GET /`. The page contains filter controls, a records table, separate QPS (`req/s`) and TTFT (`s`) SVG overview charts ordered by test start time, and a 15-second refresh timer.
- [x] Run `uv run pytest tests/test_results.py tests/test_web.py -q`; expect PASS.
- [x] Commit with `git commit -m "feat: add benchmark results web dashboard"`.

### Task 3: Make the dashboard share serve lifecycle

**Files:** `src/lmcat/web.py`, `src/lmcat/worker.py`, `src/lmcat/cli.py`, `tests/test_worker.py`, `tests/test_cli.py`

- [x] Write failing tests for scheduler-mode `WebServer.start()` then `WebServer.stop()` ownership, web health in `lmcat serve status`, and the top-level `lmcat status` alias.
- [x] Run `uv run pytest tests/test_worker.py tests/test_cli.py -q`; confirm failure.
- [x] Implement a threaded `WebServer` wrapper around `uvicorn.Server`, local health probing, and graceful shutdown. Start it only for `serve start` scheduler mode; leave it up while a stop-requested daily cycle finishes; stop and join it from the worker `finally` block. Factor a common status renderer and add `lmcat status` as an alias for `lmcat serve status`.
- [x] Run `uv run pytest tests/test_worker.py tests/test_cli.py -q`; expect PASS.
- [x] Commit with `git commit -m "feat: manage dashboard with serve lifecycle"`.

### Task 4: Document and verify

**Files:** `README.md`, `docs/superpowers/plans/2026-07-29-serve-web-ui.md`

- [x] Document the `serve.web_host: 0.0.0.0` and `serve.web_port: 8999` defaults, `lmcat status`, LAN/no-auth caution, dashboard URL, supported filters, and the two overview charts.
- [x] Run `uv run pytest -q && uv run ruff check . && uv run ruff format --check . && git diff --check`; expect all commands to succeed.
- [x] Commit with `git commit -m "docs: describe serve dashboard"`.
