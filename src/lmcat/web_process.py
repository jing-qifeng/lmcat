"""Own the lifecycle of the background lmcat site."""

from __future__ import annotations

import json
import os
import signal
import subprocess
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from lmcat.paths import ensure_home
from lmcat.process import _process_exists, _process_start_marker, _terminate_group

try:
    import fcntl
except ImportError:  # pragma: no cover - only Linux is supported
    fcntl = None


class WebProcessError(RuntimeError):
    """A site lifecycle operation could not be completed safely."""


@dataclass(frozen=True)
class WebProcessState:
    pid: int
    session_id: int
    started_at: str
    start_marker: str
    command: list[str]
    termination_requested_at: str | None = None


@dataclass(frozen=True)
class WebProcessStatus:
    state: str
    pid: int | None
    started_at: str | None


class WebProcessManager:
    """Start, inspect, and gracefully stop one site process."""

    def __init__(self, home: Path):
        self.home = ensure_home(home)
        self.state_path = self.home / "run" / "web.json"
        self.lock_path = self.home / "run" / "web.lock"
        self.log_path = self.home / "logs" / "web.log"

    @contextmanager
    def lifecycle_lock(self) -> Iterator[None]:
        if fcntl is None:
            raise WebProcessError("file locking is unavailable")
        with self.lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def read_state(self) -> WebProcessState | None:
        if not self.state_path.is_file():
            return None
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
            return WebProcessState(
                pid=int(value["pid"]),
                session_id=int(value["session_id"]),
                started_at=str(value["started_at"]),
                start_marker=str(value["start_marker"]),
                command=[str(item) for item in value["command"]],
                termination_requested_at=value.get("termination_requested_at"),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise WebProcessError(
                f"invalid web state file: {self.state_path}"
            ) from exc

    def _write_state(self, state: WebProcessState) -> None:
        temporary = self.state_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(asdict(state), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(self.state_path)

    @staticmethod
    def _alive(state: WebProcessState) -> bool:
        if not _process_exists(state.pid):
            return False
        marker = _process_start_marker(state.pid)
        return marker is not None and marker == state.start_marker

    def status(self) -> WebProcessStatus:
        state = self.read_state()
        if state is None:
            return WebProcessStatus("stopped", None, None)
        if not self._alive(state):
            return WebProcessStatus("stale", state.pid, state.started_at)
        status_name = (
            "stopping" if state.termination_requested_at is not None else "running"
        )
        return WebProcessStatus(status_name, state.pid, state.started_at)

    def start(self, command: list[str]) -> WebProcessState:
        with self.lifecycle_lock():
            existing = self.read_state()
            if existing is not None and self._alive(existing):
                raise WebProcessError(
                    f"lmcat web is already running with PID {existing.pid}"
                )
            self.state_path.unlink(missing_ok=True)
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with self.log_path.open("a", encoding="utf-8") as log:
                    process = subprocess.Popen(
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                        text=True,
                    )
            except OSError as exc:
                raise WebProcessError(f"failed to start lmcat web: {exc}") from exc
            marker = _process_start_marker(process.pid)
            if marker is None:
                _terminate_group(process.pid, process.pid, timeout=1, force=True)
                raise WebProcessError(
                    "started lmcat web but could not identify its process"
                )
            state = WebProcessState(
                pid=process.pid,
                session_id=os.getsid(process.pid),
                started_at=datetime.now(timezone.utc).isoformat(),
                start_marker=marker,
                command=list(command),
            )
            try:
                self._write_state(state)
            except OSError as exc:
                _terminate_group(process.pid, state.session_id, timeout=1, force=True)
                raise WebProcessError(
                    f"could not record lmcat web process state: {exc}"
                ) from exc
            return state

    def stop(self) -> WebProcessStatus:
        with self.lifecycle_lock():
            state = self.read_state()
            if state is None:
                return WebProcessStatus("stopped", None, None)
            if not self._alive(state):
                self.state_path.unlink(missing_ok=True)
                return WebProcessStatus("stopped", None, None)
            if state.termination_requested_at is None:
                state = replace(
                    state,
                    termination_requested_at=datetime.now(timezone.utc).isoformat(),
                )
                self._write_state(state)
                try:
                    os.kill(state.pid, signal.SIGTERM)
                except ProcessLookupError:
                    self.state_path.unlink(missing_ok=True)
                    return WebProcessStatus("stopped", None, None)
            return WebProcessStatus("stopping", state.pid, state.started_at)

    def clear_current_process(self) -> None:
        """Remove state only when called by the currently recorded worker."""
        with self.lifecycle_lock():
            state = self.read_state()
            if state is not None and state.pid == os.getpid():
                self.state_path.unlink(missing_ok=True)

    def read_logs(self, *, lines: int = 100) -> str:
        if lines < 1:
            raise WebProcessError("line count must be at least 1")
        if not self.log_path.is_file():
            return ""
        with self.log_path.open(encoding="utf-8", errors="replace") as stream:
            return "".join(deque(stream, maxlen=lines))
