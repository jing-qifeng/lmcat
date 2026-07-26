from __future__ import annotations

import sys
import time
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

import pytest

from lmcat.config import VLLMConfig
from lmcat.process import ProcessError, VLLMProcessManager


@pytest.fixture
def fake_config() -> VLLMConfig:
    return VLLMConfig(
        command=(
            sys.executable,
            "-c",
            "import time; print('service booted', flush=True); time.sleep(30)",
        ),
        env={},
        health_url="http://127.0.0.1:1/v1/models",
        startup_timeout=0.2,
        stop_timeout=2,
    )


@pytest.fixture
def manager(tmp_path: Path):
    value = VLLMProcessManager(tmp_path)
    yield value
    with suppress(ProcessError):
        value.stop(timeout=1, force=True)


def test_start_records_pid_and_routes_output(
    manager: VLLMProcessManager, fake_config: VLLMConfig
):
    state = manager.start(fake_config, wait=False)

    status = manager.status(fake_config)
    assert state.pid > 0
    assert status.process_alive
    assert status.state == "starting"
    for _ in range(20):
        if "service booted" in manager.read_logs(lines=10):
            break
        time.sleep(0.02)
    assert "service booted" in manager.read_logs(lines=10)


def test_start_rejects_second_owned_process(
    manager: VLLMProcessManager, fake_config: VLLMConfig
):
    manager.start(fake_config, wait=False)

    with pytest.raises(ProcessError, match="already running"):
        manager.start(fake_config, wait=False)


def test_stale_pid_file_is_not_running(
    manager: VLLMProcessManager, fake_config: VLLMConfig
):
    manager.write_state(
        {
            "pid": 99_999_999,
            "started_at": "2026-07-26T00:00:00+00:00",
            "start_marker": "missing",
            "command": ["vllm"],
        }
    )

    status = manager.status(fake_config)

    assert status.state == "stale"
    assert not status.process_alive


def test_stop_terminates_owned_process(
    manager: VLLMProcessManager, fake_config: VLLMConfig
):
    manager.start(fake_config, wait=False)

    manager.stop(timeout=2)

    assert manager.status(fake_config).state == "stopped"
    assert not manager.state_path.exists()


def test_start_wait_reports_early_process_exit(
    manager: VLLMProcessManager, fake_config: VLLMConfig
):
    config = replace(
        fake_config,
        command=(sys.executable, "-c", "raise SystemExit(7)"),
        startup_timeout=1,
    )

    with pytest.raises(ProcessError, match="exited before becoming ready"):
        manager.start(config, wait=True)
