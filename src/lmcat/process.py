"""Own the lifecycle of the vLLM process started by lmcat."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from collections import deque
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from lmcat.config import VLLMConfig
from lmcat.paths import ensure_home

try:
    import fcntl
except ImportError:  # pragma: no cover - lmcat only supports Unix-like Linux hosts
    fcntl = None


class ProcessError(RuntimeError):
    """A vLLM lifecycle operation could not be completed safely."""


@dataclass(frozen=True)
class ProcessState:
    pid: int
    started_at: str
    start_marker: str
    command: list[str]
    startup_timeout: float
    session_id: int
    termination_requested_at: str | None = None


@dataclass(frozen=True)
class ProcessStatus:
    state: str
    process_alive: bool
    endpoint_ready: bool
    pid: int | None
    started_at: str | None


def _process_exists(pid: int) -> bool:
    try:
        waited_pid, _ = os.waitpid(pid, os.WNOHANG)
        if waited_pid == pid:
            return False
    except ChildProcessError:
        # A later lmcat invocation is not the parent of the background process.
        pass
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        with suppress(IndexError, OSError):
            return (
                proc_stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
                != "Z"
            )
    with suppress(OSError, subprocess.CalledProcessError):
        result = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            check=True,
            capture_output=True,
            text=True,
        )
        return not result.stdout.strip().startswith("Z")
    return True


def _process_start_marker(pid: int) -> str | None:
    """Return an OS-derived marker that changes when a PID is reused."""
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        try:
            # Field 22 is process start time. Account for spaces in `(comm)`.
            after_command = proc_stat.read_text(encoding="utf-8").rsplit(")", 1)[1]
            return after_command.split()[19]
        except (IndexError, OSError):
            return None
    try:
        result = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    marker = result.stdout.strip()
    return marker or None


def process_group_belongs_to_session(group_id: int, session_id: int) -> bool:
    """Return whether this session still has a live member in the process group."""
    proc = Path("/proc")
    if proc.is_dir():
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            with suppress(IndexError, OSError, ValueError):
                fields = (
                    (entry / "stat")
                    .read_text(encoding="utf-8")
                    .rsplit(")", 1)[1]
                    .split()
                )
                if (
                    int(fields[2]) == group_id
                    and int(fields[3]) == session_id
                    and fields[0] != "Z"
                ):
                    return True
        return False
    with suppress(OSError, subprocess.CalledProcessError):
        result = subprocess.run(
            ["ps", "-axo", "pid=,pgid=,stat="],
            check=True,
            capture_output=True,
            text=True,
        )
        for line in result.stdout.splitlines():
            fields = line.split(maxsplit=2)
            if len(fields) != 3:
                continue
            pid, process_group, status = int(fields[0]), int(fields[1]), fields[2]
            with suppress(ProcessLookupError, PermissionError):
                if (
                    process_group == group_id
                    and os.getsid(pid) == session_id
                    and not status.startswith("Z")
                ):
                    return True
    return False


def _terminate_group(
    group_id: int, session_id: int, *, timeout: float, force: bool
) -> bool:
    """Terminate a process group and return whether every live member exited."""
    with suppress(ProcessLookupError):
        os.killpg(group_id, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_group_belongs_to_session(group_id, session_id):
            return True
        time.sleep(0.05)
    if not force:
        return False
    with suppress(ProcessLookupError):
        os.killpg(group_id, signal.SIGKILL)
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        if not process_group_belongs_to_session(group_id, session_id):
            return True
        time.sleep(0.05)
    return not process_group_belongs_to_session(group_id, session_id)


class VLLMProcessManager:
    """Start, inspect, log, and stop one owned vLLM process."""

    def __init__(self, home: Path):
        self.home = ensure_home(home)
        self.state_path = self.home / "run" / "vllm.json"
        self.lock_path = self.home / "run" / "vllm.lock"
        self.log_path = self.home / "logs" / "vllm.log"

    @contextmanager
    def lifecycle_lock(self):
        """Serialize lifecycle mutations across lmcat processes."""
        if fcntl is None:
            raise ProcessError("lifecycle locking is unavailable on this platform")
        with self.lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def write_state(self, state: ProcessState | dict[str, Any]) -> None:
        payload = asdict(state) if isinstance(state, ProcessState) else state
        temporary = self.state_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(self.state_path)

    def _read_state(self) -> ProcessState | None:
        if not self.state_path.is_file():
            return None
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            return ProcessState(
                pid=int(payload["pid"]),
                started_at=str(payload["started_at"]),
                start_marker=str(payload["start_marker"]),
                command=[str(item) for item in payload.get("command", [])],
                startup_timeout=float(payload.get("startup_timeout", 1800)),
                session_id=int(payload.get("session_id", payload["pid"])),
                termination_requested_at=payload.get("termination_requested_at"),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ProcessError(
                f"invalid process state file: {self.state_path}"
            ) from exc

    def _is_owned_and_alive(self, state: ProcessState) -> bool:
        if not _process_exists(state.pid):
            return False
        marker = _process_start_marker(state.pid)
        return marker is not None and marker == state.start_marker

    @staticmethod
    def _endpoint_ready(url: str) -> bool:
        try:
            with httpx.Client(trust_env=False, timeout=1) as client:
                return client.get(url).is_success
        except httpx.HTTPError:
            return False

    def status(self, config: VLLMConfig) -> ProcessStatus:
        state = self._read_state()
        checked_at = datetime.now(timezone.utc)
        ready = self._endpoint_ready(config.health_url)
        if state is None:
            return ProcessStatus(
                state="external" if ready else "stopped",
                process_alive=False,
                endpoint_ready=ready,
                pid=None,
                started_at=None,
            )
        alive = self._is_owned_and_alive(state)
        if not alive:
            status_name = "stale"
        elif ready:
            status_name = "ready"
        else:
            started = datetime.fromisoformat(state.started_at)
            age = (checked_at - started).total_seconds()
            status_name = "starting" if age < state.startup_timeout else "unhealthy"
        return ProcessStatus(
            state=status_name,
            process_alive=alive,
            endpoint_ready=ready,
            pid=state.pid,
            started_at=state.started_at,
        )

    def start(self, config: VLLMConfig, *, wait: bool = True) -> ProcessState:
        with self.lifecycle_lock():
            existing = self._read_state()
            if existing is not None and self._is_owned_and_alive(existing):
                raise ProcessError(f"vLLM is already running with PID {existing.pid}")
            if self._endpoint_ready(config.health_url):
                raise ProcessError(
                    f"vLLM endpoint {config.health_url} is already ready but is not "
                    "owned by this lmcat instance"
                )

            environment = os.environ.copy()
            environment.update(config.env)
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with self.log_path.open("a", encoding="utf-8") as log_file:
                    process = subprocess.Popen(
                        config.command,
                        stdin=subprocess.DEVNULL,
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                        env=environment,
                        start_new_session=True,
                        text=True,
                    )
            except OSError as exc:
                raise ProcessError(f"failed to start vLLM: {exc}") from exc

            marker = _process_start_marker(process.pid)
            if marker is None:
                _terminate_group(process.pid, process.pid, timeout=1, force=True)
                raise ProcessError(
                    "started vLLM but could not identify the new process"
                )
            state = ProcessState(
                pid=process.pid,
                started_at=datetime.now(timezone.utc).isoformat(),
                start_marker=marker,
                command=list(config.command),
                startup_timeout=config.startup_timeout,
                session_id=os.getsid(process.pid),
            )
            try:
                self.write_state(state)
            except OSError as exc:
                _terminate_group(process.pid, process.pid, timeout=1, force=True)
                raise ProcessError(
                    f"could not record vLLM process state: {exc}"
                ) from exc
        if wait:
            self.wait_until_ready(config, timeout=config.startup_timeout)
        return state

    def wait_until_ready(self, config: VLLMConfig, *, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.status(config)
            if not status.process_alive:
                raise ProcessError(
                    f"vLLM exited before becoming ready; inspect {self.log_path}"
                )
            if status.endpoint_ready:
                return
            time.sleep(min(0.25, max(0.01, deadline - time.monotonic())))
        raise ProcessError(
            f"vLLM did not become ready within {timeout:g}s; inspect {self.log_path}"
        )

    def stop(self, *, timeout: float, force: bool = False) -> None:
        with self.lifecycle_lock():
            state = self._read_state()
            if state is None:
                return
            owned_leader = self._is_owned_and_alive(state)
            residual_group = process_group_belongs_to_session(
                state.pid, state.session_id
            )
            if not owned_leader and not residual_group:
                self.state_path.unlink(missing_ok=True)
                return
            if state.termination_requested_at is None:
                state = replace(
                    state,
                    termination_requested_at=datetime.now(timezone.utc).isoformat(),
                )
                try:
                    self.write_state(state)
                except OSError as exc:
                    raise ProcessError(
                        f"could not record vLLM termination state: {exc}"
                    ) from exc
            stopped = _terminate_group(
                state.pid, state.session_id, timeout=timeout, force=force
            )
            if not stopped:
                action = " even after SIGKILL" if force else "; rerun with --force"
                raise ProcessError(
                    f"vLLM process group did not stop within {timeout:g}s{action}"
                )
            self.state_path.unlink(missing_ok=True)

    def read_logs(self, *, lines: int = 100) -> str:
        if lines < 1:
            raise ProcessError("line count must be at least 1")
        if not self.log_path.is_file():
            return ""
        with self.log_path.open(encoding="utf-8", errors="replace") as stream:
            return "".join(deque(stream, maxlen=lines))
