from __future__ import annotations

import sys
import threading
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


def test_start_rejects_ready_endpoint_not_owned_by_lmcat(
    manager: VLLMProcessManager,
    fake_config: VLLMConfig,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(manager, "_endpoint_ready", lambda _url: True)

    with pytest.raises(ProcessError, match="already ready but is not owned"):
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


def test_wait_requires_owned_process_even_when_endpoint_is_ready(
    manager: VLLMProcessManager,
    fake_config: VLLMConfig,
    monkeypatch: pytest.MonkeyPatch,
):
    manager.write_state(
        {
            "pid": 99_999_999,
            "started_at": "2026-07-26T00:00:00+00:00",
            "start_marker": "missing",
            "command": ["vllm"],
        }
    )
    monkeypatch.setattr(manager, "_endpoint_ready", lambda _url: True)

    with pytest.raises(ProcessError, match="exited before becoming ready"):
        manager.wait_until_ready(fake_config, timeout=0.1)


def test_state_write_failure_terminates_untracked_process(
    manager: VLLMProcessManager,
    fake_config: VLLMConfig,
    monkeypatch: pytest.MonkeyPatch,
):
    started_pid: list[int] = []

    def fail_write(state):
        started_pid.append(state.pid)
        raise OSError("disk full")

    monkeypatch.setattr(manager, "write_state", fail_write)

    with pytest.raises(ProcessError, match="record vLLM process state"):
        manager.start(fake_config, wait=False)

    assert started_pid
    for _ in range(40):
        try:
            import os

            os.kill(started_pid[0], 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("untracked process remained alive")


def test_lifecycle_lock_excludes_another_manager(tmp_path: Path):
    first = VLLMProcessManager(tmp_path)
    second = VLLMProcessManager(tmp_path)
    acquired = threading.Event()

    def acquire_second():
        with second.lifecycle_lock():
            acquired.set()

    with first.lifecycle_lock():
        thread = threading.Thread(target=acquire_second)
        thread.start()
        assert not acquired.wait(0.1)
    thread.join(timeout=1)

    assert acquired.is_set()


def test_force_stop_kills_workers_after_group_leader_exits(
    manager: VLLMProcessManager, fake_config: VLLMConfig, tmp_path: Path
):
    child_pid_path = tmp_path / "worker.pid"
    worker = (
        "import os,signal,time,pathlib;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        f"pathlib.Path({str(child_pid_path)!r}).write_text(str(os.getpid()));"
        "time.sleep(30)"
    )
    leader = (
        "import subprocess,sys,time;"
        f"subprocess.Popen([sys.executable,'-c',{worker!r}]);"
        "time.sleep(30)"
    )
    config = replace(fake_config, command=(sys.executable, "-c", leader))
    manager.start(config, wait=False)
    for _ in range(40):
        if child_pid_path.exists():
            break
        time.sleep(0.05)
    child_pid = int(child_pid_path.read_text())

    manager.stop(timeout=0.1, force=True)

    for _ in range(40):
        try:
            import os

            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("worker process remained alive after force stop")


def test_force_retry_kills_residual_group_after_graceful_timeout(
    manager: VLLMProcessManager, fake_config: VLLMConfig, tmp_path: Path
):
    child_pid_path = tmp_path / "retry-worker.pid"
    worker = (
        "import os,signal,time,pathlib;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        f"pathlib.Path({str(child_pid_path)!r}).write_text(str(os.getpid()));"
        "time.sleep(30)"
    )
    leader = (
        "import subprocess,sys,time;"
        f"subprocess.Popen([sys.executable,'-c',{worker!r}]);"
        "time.sleep(30)"
    )
    config = replace(fake_config, command=(sys.executable, "-c", leader))
    manager.start(config, wait=False)
    for _ in range(40):
        if child_pid_path.exists():
            break
        time.sleep(0.05)
    child_pid = int(child_pid_path.read_text())

    with pytest.raises(ProcessError, match="rerun with --force"):
        manager.stop(timeout=0.1)

    manager.stop(timeout=0.1, force=True)

    assert not manager.state_path.exists()
    for _ in range(40):
        try:
            import os

            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("residual worker remained alive after force retry")


def test_stop_kills_residual_group_when_leader_crashed_before_first_stop(
    manager: VLLMProcessManager, fake_config: VLLMConfig, tmp_path: Path
):
    child_pid_path = tmp_path / "crash-worker.pid"
    worker = (
        "import os,signal,time,pathlib;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        f"pathlib.Path({str(child_pid_path)!r}).write_text(str(os.getpid()));"
        "time.sleep(30)"
    )
    leader = (
        "import subprocess,sys,time;"
        f"subprocess.Popen([sys.executable,'-c',{worker!r}]);"
        "time.sleep(0.1)"
    )
    config = replace(fake_config, command=(sys.executable, "-c", leader))
    manager.start(config, wait=False)
    for _ in range(40):
        if child_pid_path.exists():
            break
        time.sleep(0.05)
    child_pid = int(child_pid_path.read_text())
    time.sleep(0.15)

    manager.stop(timeout=0.1, force=True)

    for _ in range(40):
        try:
            import os

            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("worker survived after its crashed leader was stopped")
