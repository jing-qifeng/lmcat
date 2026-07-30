# Repository Guidelines

## Project Structure & Module Organization

`lmcat` is a Python 3.10+ CLI for managing vLLM and LMCache benchmarks on
Linux/Ascend systems. Production code lives in `src/lmcat/`. Keep command wiring
in `cli.py`, configuration parsing in `config.py`, process lifecycle logic in
`process.py`, `bench_process.py`, and `serve_process.py`, and persistence or
metric normalization in `results.py` and `benchmark.py`.

Tests mirror modules under `tests/` using names such as `test_process.py`.
Design notes and implementation plans live in `docs/superpowers/plans/`.
Generated directories such as `dist/`, `.venv/`, and local caches should not be
committed.

## Build, Test, and Development Commands

- `uv sync --dev` installs runtime and development dependencies.
- `uv run lmcat --help` runs the CLI directly from the checkout.
- `uv run pytest -q` runs the complete test suite.
- `uv run pytest tests/test_process.py -v` runs a focused module during
  development.
- `uv run ruff check .` checks imports, common bugs, and style violations.
- `uv run ruff format --check .` verifies formatting; use
  `uv run ruff format .` to apply it.
- `uv build` creates source and wheel distributions in `dist/`.

## Coding Style & Naming Conventions

Use four-space indentation, type annotations, and small modules with explicit
responsibilities. Ruff targets Python 3.10, enforces an 88-character line
length, and enables `E`, `F`, `I`, `UP`, `B`, and `SIM` rules. Use `snake_case`
for functions and modules, `PascalCase` for classes, and descriptive exception
names such as `ProcessError`. Pass external commands as argument lists; do not
introduce shell strings, background operators, or redirection.

## Testing Guidelines

Use pytest functions named `test_<behavior>` and fixtures for temporary homes,
repositories, and process managers. Tests must not depend on Ascend hardware,
live vLLM services, or a user's `~/.lmcat`; isolate state with `tmp_path` and
`monkeypatch`. Cover success, validation failures, stale process state, and
cleanup paths when changing lifecycle code. No numeric coverage threshold is
configured, but every behavior change should include a regression test.

## Commit & Pull Request Guidelines

Recent history uses Conventional Commit subjects such as `feat: ...` and
`fix: ...`; keep subjects imperative, concise, and scoped to one change. Pull
requests should explain user-visible behavior, identify risky process or
filesystem effects, link relevant issues, and list verification commands.
Include CLI output or screenshots when help text or tables change.
