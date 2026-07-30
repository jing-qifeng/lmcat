from __future__ import annotations

import os
import signal
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest

from lmcat.serve_process import ServeProcessError, ServeProcessManager


@pytest.fixture
def manager(tmp_path: Path):
    value = ServeProcessManager(tmp_path)
    yield value
    state = value.read_state()
    if state is not None:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(state.pid, signal.SIGKILL)


def sleeping_command() -> list[str]:
    return [
        sys.executable,
        "-c",
        (
            "import signal,time;"
            "signal.signal(signal.SIGTERM,lambda *_: None);"
            "time.sleep(30)"
        ),
    ]


def test_start_records_background_scheduler(manager: ServeProcessManager):
    state = manager.start(sleeping_command(), schedule="02:00", mode="scheduler")

    status = manager.status()
    assert state.pid > 0
    assert status.state == "running"
    assert status.pid == state.pid
    assert status.schedule == "02:00"
    assert status.mode == "scheduler"


def test_start_records_now_mode(manager: ServeProcessManager):
    state = manager.start(sleeping_command(), schedule="02:00", mode="now")

    assert state.mode == "now"
    assert manager.status().mode == "now"


def test_start_rejects_second_scheduler(manager: ServeProcessManager):
    manager.start(sleeping_command(), schedule="02:00", mode="scheduler")

    with pytest.raises(ServeProcessError, match="already running"):
        manager.start(sleeping_command(), schedule="02:00", mode="once")


def test_stop_only_triggers_graceful_shutdown_and_returns(
    manager: ServeProcessManager,
):
    manager.start(sleeping_command(), schedule="02:00", mode="scheduler")
    time.sleep(0.05)
    started = time.monotonic()

    status = manager.stop()

    assert time.monotonic() - started < 0.5
    assert status.state == "stopping"
    assert manager.status().state == "stopping"


def test_stop_is_idempotent_without_state(manager: ServeProcessManager):
    status = manager.stop()

    assert status.state == "stopped"
