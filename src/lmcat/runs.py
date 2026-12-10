"""Managed test runs. These functions are the test half of the lmcat operation list."""

from __future__ import annotations

from pathlib import Path

from lmcat.bench_process import (
    BenchmarkProcessManager,
    BenchmarkProcessState,
    ManagedBenchmark,
)
from lmcat.cases import resolve_case_name
from lmcat.config import Config
from lmcat.execenv import resolve_exec_env
from lmcat.worker import benchmark_worker_command


def start_test(
    config: Config,
    *,
    mode: str = "finite",
    benchmark: str | None = None,
    duration: int | None = None,
    exec_env: str | None = None,
    case: str | None = None,
) -> BenchmarkProcessState:
    """Start one managed benchmark on ``exec_env`` (default ``local``)."""
    ref = _canonical_ref(config.home, exec_env)
    selected = resolve_case_name(config.home, case)
    command = benchmark_worker_command(
        config.path,
        mode=mode,
        benchmark=benchmark,
        duration=duration,
        exec_env=ref,
        case=selected,
    )
    return BenchmarkProcessManager(config.home).start(
        command, mode=mode, exec_env=ref
    )


def stop_test(
    home: Path, *, exec_env: str | None = None, timeout: float = 5
) -> None:
    """Stop the managed benchmark on ``exec_env``. ``None`` stops the local one."""
    ref = _canonical_ref(home, exec_env)
    BenchmarkProcessManager(home).stop(timeout=timeout, exec_env=ref)


def list_tests(home: Path) -> list[ManagedBenchmark]:
    """Return every managed benchmark lmcat still has a state file for."""
    return BenchmarkProcessManager(home).list_managed()


def read_test_log(
    home: Path, *, exec_env: str | None = None, lines: int = 100
) -> str:
    """Return the last ``lines`` of the managed benchmark log on ``exec_env``."""
    return BenchmarkProcessManager(home).read_logs(
        exec_env=_canonical_ref(home, exec_env), lines=lines
    )


def test_log_path(home: Path, *, exec_env: str | None = None) -> Path:
    """Return the log file for the managed benchmark on ``exec_env``."""
    return BenchmarkProcessManager(home).log_file(_canonical_ref(home, exec_env))


def _canonical_ref(home: Path, exec_env: str | None) -> str | None:
    """Return ``None`` for the local slot, otherwise the registered canonical ref."""
    if exec_env is None or exec_env.strip() in {"", "local"}:
        return None
    return resolve_exec_env(home, exec_env, require_enabled=True).ref
