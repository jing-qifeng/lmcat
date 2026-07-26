# lmcat Initial CLI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an installable Linux CLI that initializes one YAML configuration, manages a background vLLM process, runs LMCache `multi_round_qa`, stores normalized results in SQLite, and lists or exports those results.

**Architecture:** Typer exposes a small command tree while focused modules own configuration, process state, benchmark execution, and SQLite persistence. External commands stay configurable as argument arrays; lmcat owns backgrounding and logs for vLLM, while benchmark CSV output is normalized into a stable result schema.

**Tech Stack:** Python 3.10+, uv, Typer, PyYAML, httpx, openpyxl, pytest, Ruff.

---

### Task 1: Package, home directory, and configuration

**Files:**
- Create: `pyproject.toml`
- Create: `src/lmcat/__init__.py`
- Create: `src/lmcat/paths.py`
- Create: `src/lmcat/config.py`
- Create: `tests/test_config.py`

- [ ] **Step 1: Write failing configuration tests**

```python
def test_home_prefers_lmcat_home(monkeypatch, tmp_path):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    assert get_home() == tmp_path


def test_init_and_load_default_config(tmp_path):
    path = initialize_home(tmp_path)
    config = load_config(path)
    assert config.vllm.command[:2] == ["vllm", "serve"]
    assert config.benchmark.kind == "multi-round-qa"
```

- [ ] **Step 2: Verify RED**

Run: `uv run pytest tests/test_config.py -v`
Expected: FAIL because `lmcat.config` and `lmcat.paths` do not exist.

- [ ] **Step 3: Implement package and validated dataclass configuration**

Implement `get_home()`, directory creation, a documented default YAML, strict required keys, environment-variable expansion, and user-facing `ConfigError`. Keep vLLM and benchmark commands as lists, never `shell=True`.

- [ ] **Step 4: Verify GREEN**

Run: `uv run pytest tests/test_config.py -v`
Expected: PASS.

### Task 2: Background vLLM lifecycle and logs

**Files:**
- Create: `src/lmcat/process.py`
- Create: `tests/test_process.py`

- [ ] **Step 1: Write failing process tests**

```python
def test_start_records_pid_and_routes_output(manager, fake_config):
    state = manager.start(fake_config, wait=False)
    assert state.pid > 0
    assert manager.status(fake_config).process_alive


def test_stale_pid_file_is_not_running(manager, fake_config):
    manager.write_state({"pid": 99999999, "started_at": "now"})
    assert manager.status(fake_config).state == "stale"


def test_stop_terminates_owned_process(manager, fake_config):
    manager.start(fake_config, wait=False)
    manager.stop(timeout=2)
    assert manager.status(fake_config).state == "stopped"
```

- [ ] **Step 2: Verify RED**

Run: `uv run pytest tests/test_process.py -v`
Expected: FAIL because the lifecycle manager does not exist.

- [ ] **Step 3: Implement lifecycle**

Start with `subprocess.Popen(..., start_new_session=True)`, append combined stdout/stderr to `logs/vllm.log`, and atomically store PID, process start ticks, command, and timestamp. On Linux verify `/proc/<pid>/stat` start ticks before treating a PID as owned. Status combines process ownership with a configurable HTTP readiness URL. Stop sends the process group `SIGTERM`, waits, and reports timeout without force-killing unless requested.

- [ ] **Step 4: Verify GREEN**

Run: `uv run pytest tests/test_process.py -v`
Expected: PASS.

### Task 3: SQLite results and Excel export

**Files:**
- Create: `src/lmcat/results.py`
- Create: `tests/test_results.py`

- [ ] **Step 1: Write failing repository tests**

```python
def test_insert_and_list_round_trip(repository):
    run_id = repository.start_run(sample_run)
    repository.finish_run(run_id, sample_metrics)
    assert repository.list_runs(full=True)[0]["status"] == "succeeded"


def test_export_xlsx_contains_headers(repository, tmp_path):
    output = repository.export_xlsx(tmp_path / "results.xlsx")
    assert load_workbook(output).active["A1"].value == "id"
```

- [ ] **Step 2: Verify RED**

Run: `uv run pytest tests/test_results.py -v`
Expected: FAIL because the result repository does not exist.

- [ ] **Step 3: Implement persistence**

Use `sqlite3` with a schema-version table and a `benchmark_runs` table containing timestamps, status, benchmark kind, model, base URL, config/commit metadata, parameters JSON, artifact paths, error text, request counts, QPS, token rates, and average TTFT. Export query results through openpyxl.

- [ ] **Step 4: Verify GREEN**

Run: `uv run pytest tests/test_results.py -v`
Expected: PASS.

### Task 4: Extensible LMCache benchmark runner

**Files:**
- Create: `src/lmcat/benchmark.py`
- Create: `tests/test_benchmark.py`

- [ ] **Step 1: Write failing benchmark tests**

```python
def test_multi_round_command_maps_config_to_official_flags(runner):
    command = runner.build_command()
    assert command[0:2] == ["python3", "/opt/LMCache/multi-round-qa.py"]
    assert command[command.index("--num-users") + 1] == "100"
    assert "--output" in command


def test_csv_is_normalized(runner, summary_csv):
    metrics = runner.summarize(summary_csv)
    assert metrics.total_requests == 2
    assert metrics.average_ttft == pytest.approx(0.15)
```

- [ ] **Step 2: Verify RED**

Run: `uv run pytest tests/test_benchmark.py -v`
Expected: FAIL because the runner does not exist.

- [ ] **Step 3: Implement runner protocol and multi-round runner**

Define a `BenchmarkRunner` protocol and registry keyed by `kind`. The multi-round implementation maps the official flags, assigns unique CSV/text artifacts, streams output to the terminal and log file, calculates normalized metrics from official CSV columns, and records both success and failure in SQLite. Busy mode repeatedly invokes the configured runner until Ctrl-C.

- [ ] **Step 4: Verify GREEN**

Run: `uv run pytest tests/test_benchmark.py -v`
Expected: PASS.

### Task 5: Typer command tree and documentation

**Files:**
- Create: `src/lmcat/cli.py`
- Create: `tests/test_cli.py`
- Create: `README.md`
- Create: `.gitignore`

- [ ] **Step 1: Write failing CLI tests**

```python
def test_root_help_lists_command_groups():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "vllm" in result.stdout
    assert "bench" in result.stdout
    assert "res" in result.stdout


def test_init_creates_config(monkeypatch, tmp_path):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0
    assert (tmp_path / "config.yaml").exists()
```

- [ ] **Step 2: Verify RED**

Run: `uv run pytest tests/test_cli.py -v`
Expected: FAIL because the CLI does not exist.

- [ ] **Step 3: Implement commands and help**

Expose `lmcat init`; `lmcat vllm start|status|logs|stop|restart|busy`; `lmcat bench run [multi-round-qa]`; and `lmcat res [--full]` plus `lmcat res xlsx`. Support root `-c/--config`, render tables with Rich/Typer, and document installation, configuration, lifecycle ownership, benchmark behavior, artifacts, SQLite, and deferred features.

- [ ] **Step 4: Verify GREEN and full quality gate**

Run:

```bash
uv run pytest -v
uv run ruff check .
uv run ruff format --check .
uv build
uv run lmcat --help
```

Expected: all commands exit 0.

