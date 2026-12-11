"""Daily LMCache-Ascend repository testing and scheduling."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

from lmcat.bench_process import (
    BenchmarkProcessError,
    BenchmarkProcessManager,
    daily_test_lock,
)
from lmcat.benchmark import detect_lmcache_version
from lmcat.config import Config
from lmcat.demo import results_database
from lmcat.process import ProcessError, VLLMProcessManager
from lmcat.results import ResultRepository, RunStart
from lmcat.worker import benchmark_worker_command


class ServiceError(RuntimeError):
    """A daily service cycle could not be completed."""


class GitRepository:
    """Perform the narrow Git operations needed by the daily service."""

    def __init__(self, path: Path, *, branch: str):
        self.path = path.expanduser().resolve()
        self.branch = branch
        if not (self.path / ".git").exists():
            raise ServiceError(f"not a Git repository: {self.path}")

    def _run(self, *arguments: str) -> str:
        try:
            result = subprocess.run(
                ["git", "-C", str(self.path), *arguments],
                check=True,
                capture_output=True,
                text=True,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            detail = getattr(exc, "stderr", "") or str(exc)
            raise ServiceError(f"git {' '.join(arguments)} failed: {detail}") from exc
        return result.stdout.strip()

    def head(self) -> str:
        return self._run("rev-parse", "HEAD")

    def ensure_submodule_recurse(self) -> None:
        """Ensure checkout and pull recurse into this repository's submodules."""
        self._run("config", "--local", "submodule.recurse", "true")
        value = self._run("config", "--local", "--get", "--bool", "submodule.recurse")
        if value != "true":
            raise ServiceError(
                f"could not enable submodule.recurse in repository: {self.path}"
            )

    def update(self) -> str:
        self.ensure_submodule_recurse()
        self._run("checkout", self.branch)
        self._run("pull", "--ff-only")
        self._run("submodule", "update", "--init", "--recursive")
        return self.head()

    def commits_after(self, previous: str | None) -> list[str]:
        head = self.head()
        if previous is None:
            return [head]
        ancestor = subprocess.run(
            [
                "git",
                "-C",
                str(self.path),
                "merge-base",
                "--is-ancestor",
                previous,
                head,
            ],
            capture_output=True,
        )
        if ancestor.returncode != 0:
            return [head]
        output = self._run("rev-list", "--reverse", f"{previous}..{head}")
        return output.splitlines() if output else []

    def checkout_commit(self, commit: str) -> None:
        self._run("checkout", "--detach", commit)
        self._run("submodule", "update", "--init", "--recursive")

    def restore_branch(self) -> None:
        self._run("checkout", self.branch)
        self._run("submodule", "update", "--init", "--recursive")

    def clean_build(self) -> None:
        build = (self.path / "build").resolve()
        if build.parent != self.path:
            raise ServiceError(f"unsafe build path: {build}")
        shutil.rmtree(build, ignore_errors=True)


def next_scheduled_time(now: datetime, schedule: str) -> datetime:
    hour, minute = (int(part) for part in schedule.split(":", 1))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return candidate if candidate > now else candidate + timedelta(days=1)


def wait_until(
    when: datetime, *, shutdown_event: threading.Event | None = None
) -> bool:
    while True:
        remaining = (when - datetime.now()).total_seconds()
        if remaining <= 0:
            return True
        delay = min(remaining, 60)
        if shutdown_event is None:
            time.sleep(delay)
        elif shutdown_event.wait(delay):
            return False


def _run_logged(command: tuple[str, ...], cwd: Path, log: Path) -> None:
    try:
        with log.open("a", encoding="utf-8") as stream:
            subprocess.run(
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                check=True,
                text=True,
            )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ServiceError(f"command failed: {' '.join(command)}: {exc}") from exc


class DailyService:
    """Run one exclusive daily test cycle and restore an idle busy workload."""

    def __init__(
        self,
        config: Config,
        *,
        repository: ResultRepository | None = None,
        git_repository: GitRepository | None = None,
        benchmark_manager: BenchmarkProcessManager | None = None,
        vllm_manager: VLLMProcessManager | None = None,
        command_runner: Callable[[tuple[str, ...], Path, Path], None] = _run_logged,
        commit_budget_seconds: float = 7200,
        reserve_seconds: int = 300,
    ):
        source = config.benchmark.source_repository
        if source is None and git_repository is None:
            raise ServiceError("benchmark.source_repository is required by lmcat serve")
        self.config = config
        self.repository = repository or ResultRepository(results_database(config.home))
        self.git = git_repository or GitRepository(
            source,
            branch=config.serve.source_branch,  # type: ignore[arg-type]
        )
        self.bench = benchmark_manager or BenchmarkProcessManager(config.home)
        self.vllm = vllm_manager or VLLMProcessManager(config.home)
        self.command_runner = command_runner
        self.commit_budget_seconds = commit_budget_seconds
        self.reserve_seconds = reserve_seconds
        self.log_path = config.home / "logs" / "serve.log"

    def _build(self) -> None:
        self.git.clean_build()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.command_runner(
            self.config.serve.uninstall_command, self.git.path, self.log_path
        )
        self.command_runner(
            self.config.serve.install_command, self.git.path, self.log_path
        )

    def _record_pre_benchmark_failure(self, commit: str, error: str) -> None:
        value = self.config.benchmark
        run_id = self.repository.start_run(
            RunStart(
                benchmark=value.kind,
                model=value.model,
                base_url=value.base_url,
                parameters={
                    "num_users": value.num_users,
                    "num_rounds": value.num_rounds,
                    "qps": value.qps,
                    "time": value.time,
                },
                config_path=str(self.config.path),
                source_commit=commit,
                lmcache_version=detect_lmcache_version(self.config),
                vllm_command=list(self.config.vllm.command),
                vllm_env=dict(self.config.vllm.env),
                benchmark_command=list(value.command),
            ),
            csv_path="",
            log_path=str(self.log_path),
        )
        self.repository.fail_run(run_id, error)

    def _test_commit(self, commit: str) -> None:
        started = time.monotonic()
        benchmark_started = False
        try:
            self.git.checkout_commit(commit)
            self._build()
            self.vllm.start(self.config.vllm, wait=True)
            elapsed = time.monotonic() - started
            duration = max(
                1,
                int(self.commit_budget_seconds - elapsed - self.reserve_seconds),
            )
            command = benchmark_worker_command(
                self.config.path,
                mode="finite",
                duration=duration if self.commit_budget_seconds else None,
            )
            self.bench.start(command, mode="finite", allow_during_daily=True)
            benchmark_started = True
            timeout = (
                max(1, self.commit_budget_seconds - elapsed)
                if self.commit_budget_seconds
                else None
            )
            return_code = self.bench.wait(timeout=timeout)
            if return_code != 0:
                raise ServiceError(f"benchmark worker exited with code {return_code}")
        except (BenchmarkProcessError, ProcessError, ServiceError) as exc:
            if not benchmark_started:
                self._record_pre_benchmark_failure(commit, str(exc))
        finally:
            with suppress(BenchmarkProcessError):
                self.bench.stop()
            with suppress(ProcessError):
                self.vllm.stop(timeout=self.config.vllm.stop_timeout, force=True)
            remaining = self.commit_budget_seconds - (time.monotonic() - started)
            if self.commit_budget_seconds and remaining > 0:
                time.sleep(remaining)

    def run_cycle(self) -> None:
        cycle_error: Exception | None = None
        with daily_test_lock(self.config.home, blocking=False):
            self.bench.stop()
            self.vllm.stop(timeout=self.config.vllm.stop_timeout, force=True)
            try:
                self.git.update()
                commits = self.git.commits_after(self.repository.latest_source_commit())
                for commit in commits:
                    self._test_commit(commit)
            except (BenchmarkProcessError, ProcessError, ServiceError) as exc:
                cycle_error = exc
            finally:
                self.git.restore_branch()
                self._build()
                self.vllm.start(self.config.vllm, wait=False)
        command = benchmark_worker_command(self.config.path, mode="busy")
        self.bench.start(command, mode="busy")
        if cycle_error is not None:
            raise ServiceError(f"daily cycle failed: {cycle_error}") from cycle_error

    def run_forever(self, *, shutdown_event: threading.Event | None = None) -> None:
        while shutdown_event is None or not shutdown_event.is_set():
            scheduled = next_scheduled_time(datetime.now(), self.config.serve.schedule)
            if not wait_until(scheduled, shutdown_event=shutdown_event):
                return
            try:
                self.run_cycle()
            except (BenchmarkProcessError, ProcessError, ServiceError) as exc:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as stream:
                    timestamp = datetime.now().isoformat(timespec="seconds")
                    stream.write(f"{timestamp} daily cycle failed: {exc}\n")
