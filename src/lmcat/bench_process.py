"""Own the single background benchmark task allowed by lmcat."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from lmcat.paths import ensure_home
from lmcat.process import (
    _process_exists,
    _process_start_marker,
    _terminate_group,
    process_group_belongs_to_session,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - only Linux is supported
    fcntl = None


class BenchmarkProcessError(RuntimeError):
    """A managed benchmark lifecycle operation failed."""


@dataclass(frozen=True)
class BenchmarkProcessState:
    pid: int
    session_id: int
    started_at: str
    start_marker: str
    command: list[str]
    mode: str


@contextmanager
def daily_test_lock(home: Path, *, blocking: bool) -> Iterator[None]:
    """Hold the lock that gives the daily test exclusive access to the NPU."""
    if fcntl is None:
        raise BenchmarkProcessError("file locking is unavailable")
    root = ensure_home(home)
    path = root / "run" / "daily-test.lock"
    with path.open("a+", encoding="utf-8") as lock:
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(lock.fileno(), flags)
        except BlockingIOError as exc:
            raise BenchmarkProcessError("a daily test is already running") from exc
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


class BenchmarkProcessManager:
    """Start and stop one detached benchmark worker."""

    def __init__(self, home: Path):
        self.home = ensure_home(home)
        self.state_path = self.home / "run" / "bench.json"
        self.lock_path = self.home / "run" / "bench.lock"
        self.log_path = self.home / "logs" / "bench-worker.log"

    @contextmanager
    def lifecycle_lock(self) -> Iterator[None]:
        if fcntl is None:
            raise BenchmarkProcessError("file locking is unavailable")
        with self.lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _read_state(self) -> BenchmarkProcessState | None:
        if not self.state_path.is_file():
            return None
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
            return BenchmarkProcessState(
                pid=int(value["pid"]),
                session_id=int(value["session_id"]),
                started_at=str(value["started_at"]),
                start_marker=str(value["start_marker"]),
                command=[str(item) for item in value["command"]],
                mode=str(value["mode"]),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise BenchmarkProcessError(
                f"invalid benchmark state file: {self.state_path}"
            ) from exc

    def _write_state(self, state: BenchmarkProcessState) -> None:
        temporary = self.state_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(asdict(state), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(self.state_path)

    @staticmethod
    def _alive(state: BenchmarkProcessState) -> bool:
        if not _process_exists(state.pid):
            return False
        marker = _process_start_marker(state.pid)
        return marker is not None and marker == state.start_marker

    def is_running(self) -> bool:
        state = self._read_state()
        return bool(
            state
            and (
                self._alive(state)
                or process_group_belongs_to_session(state.pid, state.session_id)
            )
        )

    def start(
        self,
        command: list[str],
        *,
        mode: str,
        allow_during_daily: bool = False,
    ) -> BenchmarkProcessState:
        if mode not in {"finite", "busy"}:
            raise BenchmarkProcessError(f"unsupported benchmark mode: {mode}")
        with self.lifecycle_lock():
            lock_context = (
                _no_lock()
                if allow_during_daily
                else daily_test_lock(self.home, blocking=False)
            )
            with lock_context:
                existing = self._read_state()
                if existing is not None and (
                    self._alive(existing)
                    or process_group_belongs_to_session(
                        existing.pid, existing.session_id
                    )
                ):
                    raise BenchmarkProcessError(
                        f"benchmark is already running with PID {existing.pid}"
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
                    raise BenchmarkProcessError(
                        f"failed to start benchmark: {exc}"
                    ) from exc
                marker = _process_start_marker(process.pid)
                if marker is None:
                    _terminate_group(process.pid, process.pid, timeout=1, force=True)
                    raise BenchmarkProcessError(
                        "started benchmark but could not identify its process"
                    )
                state = BenchmarkProcessState(
                    pid=process.pid,
                    session_id=os.getsid(process.pid),
                    started_at=datetime.now(timezone.utc).isoformat(),
                    start_marker=marker,
                    command=list(command),
                    mode=mode,
                )
                try:
                    self._write_state(state)
                except OSError as exc:
                    _terminate_group(
                        process.pid, state.session_id, timeout=1, force=True
                    )
                    raise BenchmarkProcessError(
                        f"could not record benchmark process state: {exc}"
                    ) from exc
                return state

    def stop(self, *, timeout: float = 5) -> None:
        with self.lifecycle_lock():
            state = self._read_state()
            if state is None:
                return
            if not (
                self._alive(state)
                or process_group_belongs_to_session(state.pid, state.session_id)
            ):
                self.state_path.unlink(missing_ok=True)
                return
            if not _terminate_group(
                state.pid, state.session_id, timeout=timeout, force=True
            ):
                raise BenchmarkProcessError(
                    f"benchmark process group {state.pid} did not stop"
                )
            self.state_path.unlink(missing_ok=True)

    def wait(self, *, timeout: float | None = None) -> int:
        state = self._read_state()
        if state is None:
            raise BenchmarkProcessError("no managed benchmark is running")
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            try:
                waited, status = os.waitpid(state.pid, os.WNOHANG)
            except ChildProcessError:
                if not self._alive(state):
                    self.state_path.unlink(missing_ok=True)
                    return 0
            else:
                if waited == state.pid:
                    self.state_path.unlink(missing_ok=True)
                    return os.waitstatus_to_exitcode(status)
            if deadline is not None and time.monotonic() >= deadline:
                raise BenchmarkProcessError("timed out waiting for benchmark")
            time.sleep(0.05)


@contextmanager
def _no_lock() -> Iterator[None]:
    yield
