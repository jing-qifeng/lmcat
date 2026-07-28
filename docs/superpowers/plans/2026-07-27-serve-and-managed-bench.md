# lmcat Serve and Managed Benchmark Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add one managed background benchmark slot, make `vllm busy` compose vLLM startup with an unlimited benchmark, and add a daily LMCache-Ascend commit-testing service with the agreed result fields.

**Architecture:** A `BenchmarkProcessManager` owns one detached worker process recorded under `run/bench.json`; both finite `bench` and unlimited `vllm busy` use that slot. A `DailyService` holds a separate non-blocking test lock, updates the configured repository, tests unseen commits oldest-first, and always restores/builds HEAD before launching busy. A `ServeProcessManager` owns the detached scheduler recorded under `run/serve.json`; `serve start/status/stop/logs/once` manage it without blocking the CLI.

**Tech Stack:** Python 3.10, Typer, subprocess/process groups, file locks, SQLite, PyYAML, pytest.

---

### Task 1: Configuration and schema v2

**Files:**
- Modify: `src/lmcat/config.py`
- Modify: `src/lmcat/results.py`
- Modify: `tests/test_config.py`
- Modify: `tests/test_results.py`

- [x] Add failing config tests for default `serve.schedule == "02:00"`, branch `main`, exact build/install command lists, and schedule validation.
- [x] Run `uv run pytest tests/test_config.py -q` and confirm the new assertions fail because `ServeConfig` does not exist.
- [x] Add `ServeConfig` and parse `serve.schedule`, `source_branch`, `uninstall_command`, and `install_command`; retain `benchmark.source_repository` as the single repository setting.
- [x] Run `uv run pytest tests/test_config.py -q` and confirm it passes.
- [x] Add failing repository tests requiring `lmcache_version`, `average_tpot_ms`, `vllm_command`, `vllm_env`, and `benchmark_command`, with JSON round trips and no migration behavior.
- [x] Run `uv run pytest tests/test_results.py -q` and confirm failure on missing fields.
- [x] Replace schema v1 with schema v2 directly, extend `RunStart`/`BenchmarkMetrics`, and update list/export handling.
- [x] Run `uv run pytest tests/test_results.py -q` and confirm it passes.

### Task 2: Metric and benchmark execution contracts

**Files:**
- Modify: `src/lmcat/benchmark.py`
- Modify: `tests/test_benchmark.py`

- [x] Add a failing CSV normalization assertion for mean per-request TPOT in milliseconds using `generation_time / max(generation_tokens - 1, 1)`.
- [x] Add failing tests that the stored row contains the effective benchmark command plus vLLM command/environment snapshots and LMCache version.
- [x] Run `uv run pytest tests/test_benchmark.py -q` and observe the expected failures.
- [x] Extend `BenchmarkMetrics`, build the effective command before creating the database row, and pass the snapshots through `RunStart`.
- [x] Run `uv run pytest tests/test_benchmark.py -q` and confirm it passes.

### Task 3: One managed background benchmark slot

**Files:**
- Create: `src/lmcat/bench_process.py`
- Create: `src/lmcat/worker.py`
- Create: `tests/test_bench_process.py`
- Modify: `src/lmcat/benchmark.py`

- [x] Add failing process tests: start returns immediately and records identity; second start is rejected; stop is idempotent; stop terminates the whole session; active daily lock rejects starts.
- [x] Run `uv run pytest tests/test_bench_process.py -q` and confirm import/API failures.
- [x] Implement the file-locked state manager using PID start markers and session/process-group verification already used by vLLM.
- [x] Implement the worker entry point for finite recorded and unlimited unrecorded runs. The worker and benchmark descendants share one managed session so `bench stop` can terminate all of them.
- [x] Run `uv run pytest tests/test_bench_process.py -q` and confirm it passes.

### Task 4: CLI bench and busy behavior

**Files:**
- Modify: `src/lmcat/cli.py`
- Modify: `tests/test_cli.py`

- [x] Add failing CLI tests for `lmcat bench`, `lmcat bench stop`, immediate return text, and `lmcat vllm busy` starting vLLM plus an unlimited benchmark.
- [x] Run the focused CLI tests and confirm the old foreground commands fail the contract.
- [x] Make the bench group callback start one finite managed job; add idempotent `bench stop`; preserve `bench run` as a compatibility alias.
- [x] Make `vllm busy` ensure/start vLLM asynchronously by launching a busy worker that waits for readiness before starting an unlimited benchmark.
- [x] Run `uv run pytest tests/test_cli.py -q` and confirm it passes.

### Task 5: Daily repository service and scheduler

**Files:**
- Create: `src/lmcat/service.py`
- Create: `tests/test_service.py`
- Modify: `src/lmcat/cli.py`
- Modify: `src/lmcat/results.py`

- [x] Add failing repository-workflow tests using a temporary Git repository: first cycle tests HEAD only; later cycles test unseen commits oldest-first; repository is restored to configured branch; an overlapping cycle cannot acquire the test lock.
- [x] Add a failing orchestration test that verifies `bench stop`, vLLM stop, clean `build/`, uninstall/install, per-commit vLLM wait and finite benchmark, then final HEAD build and busy launch.
- [x] Run `uv run pytest tests/test_service.py -q` and confirm failures.
- [x] Implement safe Git commands without `shell=True`, exact in-repository build cleanup, configurable install commands, and the `try/finally` restore/latest-busy behavior.
- [x] Implement the daily scheduler using local time, default `02:00`, no catch-up, and no overlapping invocation.
- [x] Add managed `lmcat serve start/status/stop/logs/once` commands.
- [x] Run `uv run pytest tests/test_service.py tests/test_cli.py -q` and confirm they pass.

### Task 6: Documentation and completion checks

**Files:**
- Modify: `README.md`
- Modify: `docs/superpowers/plans/2026-07-27-serve-and-managed-bench.md`

- [x] Update commands, config, process-state layout, database field units, service cycle, and Linux/Ascend validation caveats.
- [x] Run `uv run pytest -q`.
- [x] Run `uv run ruff check .` and `uv run ruff format --check .`.
- [x] Run `uv build`.
- [x] Inspect `git diff --check`, `git status --short`, and the complete diff against every SiYuan requirement.
- [x] Mark completed plan checkboxes only after the corresponding verification evidence exists.
