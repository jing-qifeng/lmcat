from __future__ import annotations

import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest

from lmcat.bench_process import (
    BenchmarkProcessError,
    BenchmarkProcessManager,
    daily_test_lock,
)


@pytest.fixture
def manager(tmp_path: Path):
    value = BenchmarkProcessManager(tmp_path)
    yield value
    with suppress(BenchmarkProcessError):
        value.stop(timeout=0.2)


def sleeping_command() -> list[str]:
    return [sys.executable, "-c", "import time; time.sleep(30)"]


def test_start_records_one_background_benchmark(
    manager: BenchmarkProcessManager,
):
    state = manager.start(sleeping_command(), mode="finite")

    assert state.pid > 0
    assert state.mode == "finite"
    assert manager.is_running()


def test_second_start_is_rejected(manager: BenchmarkProcessManager):
    manager.start(sleeping_command(), mode="finite")

    with pytest.raises(BenchmarkProcessError, match="already running"):
        manager.start(sleeping_command(), mode="busy")


def test_stop_is_idempotent_and_terminates_task(
    manager: BenchmarkProcessManager,
):
    manager.start(sleeping_command(), mode="finite")

    manager.stop(timeout=0.2)
    manager.stop(timeout=0.2)

    assert not manager.is_running()
    assert not manager.state_path.exists()


def test_daily_test_lock_rejects_new_benchmark(
    manager: BenchmarkProcessManager,
):
    with (
        daily_test_lock(manager.home, blocking=False),
        pytest.raises(BenchmarkProcessError, match="daily test"),
    ):
        manager.start(sleeping_command(), mode="finite")


def test_wait_returns_worker_exit_code(manager: BenchmarkProcessManager):
    manager.start(
        [sys.executable, "-c", "import time; time.sleep(.05); raise SystemExit(7)"],
        mode="finite",
    )

    assert manager.wait(timeout=2) == 7
    time.sleep(0.02)
    assert not manager.is_running()
