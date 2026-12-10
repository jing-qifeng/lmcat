"""Extensible benchmark execution and metric normalization."""

from __future__ import annotations

import csv
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from statistics import fmean
from typing import Protocol

from lmcat.config import Config
from lmcat.execenv import ExecEnv
from lmcat.executor import ExecError, ProcessExecutor, RemoteWorkload
from lmcat.process import process_group_belongs_to_session
from lmcat.results import BenchmarkMetrics, ResultRepository, RunStart

MANAGED_FLAGS = frozenset(
    {
        "--num-users",
        "--num-rounds",
        "--qps",
        "--shared-system-prompt",
        "--user-history-prompt",
        "--answer-len",
        "--model",
        "--base-url",
        "--log-interval",
        "--output",
        "--time",
    }
)


class BenchmarkError(RuntimeError):
    """A benchmark could not run or produce usable results."""


def detect_lmcache_version(config: Config) -> str | None:
    """Read LMCache from lmcat's environment or the benchmark interpreter."""
    try:
        return package_version("lmcache")
    except PackageNotFoundError:
        pass
    interpreter = config.benchmark.command[0]
    script = "import importlib.metadata;print(importlib.metadata.version('lmcache'))"
    try:
        result = subprocess.run(
            [interpreter, "-c", script],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    value = result.stdout.strip()
    return value or None


class BenchmarkRunner(Protocol):
    def run(
        self,
        *,
        source_commit: str | None = None,
        record: bool = True,
        managed_session: bool = False,
        exec_env: ExecEnv | None = None,
    ) -> BenchmarkMetrics: ...


class _TerminationSignal(Exception):
    def __init__(self, signum: int):
        super().__init__(signal.Signals(signum).name)
        self.signum = signum


@contextmanager
def _termination_handlers():
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous: dict[int, object] = {}

    def terminate(signum, _frame):
        raise _TerminationSignal(signum)

    for signum in (signal.SIGTERM, signal.SIGHUP):
        previous[signum] = signal.getsignal(signum)
        signal.signal(signum, terminate)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def terminate_process_group(
    process: subprocess.Popen[str], *, timeout: float = 5
) -> None:
    """Bound cleanup so Ctrl-C cannot hang on a benchmark that ignores TERM."""
    if not process_group_belongs_to_session(process.pid, process.pid):
        return
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        process.poll()
        if not process_group_belongs_to_session(process.pid, process.pid):
            return
        time.sleep(0.05)
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        process.poll()
        if not process_group_belongs_to_session(process.pid, process.pid):
            return
        time.sleep(0.05)
    raise BenchmarkError(f"benchmark process group {process.pid} survived SIGKILL")


@dataclass(frozen=True)
class _RemoteTarget:
    env: ExecEnv
    remote_csv: str
    pid_file: str


def _retarget_output(command: list[str], output: str) -> list[str]:
    index = command.index("--output")
    updated = list(command)
    updated[index + 1] = output
    return updated


def _stop_attached(process: subprocess.Popen[str], *, managed_session: bool) -> None:
    """Stop an ssh session that is carrying a remote benchmark."""
    if process.poll() is not None:
        return
    if not managed_session:
        with suppress(BenchmarkError):
            terminate_process_group(process)
        return
    with suppress(ProcessLookupError):
        os.kill(process.pid, signal.SIGTERM)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.05)
    with suppress(ProcessLookupError):
        os.kill(process.pid, signal.SIGKILL)


class MultiRoundQARunner:
    """Run LMCache's official multi_round_qa benchmark."""

    kind = "multi-round-qa"

    def __init__(
        self,
        config: Config,
        repository: ResultRepository,
        *,
        executor: ProcessExecutor | None = None,
    ):
        self.config = config
        self.repository = repository
        self.executor = executor or ProcessExecutor()

    @classmethod
    def for_config(
        cls, config: Config, repository: ResultRepository
    ) -> BenchmarkRunner:
        runners: dict[str, type[MultiRoundQARunner]] = {cls.kind: cls}
        runner_type = runners.get(config.benchmark.kind)
        if runner_type is None:
            supported = ", ".join(sorted(runners))
            raise BenchmarkError(
                f"unsupported benchmark {config.benchmark.kind!r}; "
                f"supported: {supported}"
            )
        return runner_type(config, repository)

    def parameters(self) -> dict[str, object]:
        value = self.config.benchmark
        return {
            "num_users": value.num_users,
            "num_rounds": value.num_rounds,
            "qps": value.qps,
            "shared_system_prompt": value.shared_system_prompt,
            "user_history_prompt": value.user_history_prompt,
            "answer_len": value.answer_len,
            "time": value.time,
            "log_interval": value.log_interval,
            "extra_args": list(value.extra_args),
        }

    def build_command(self, output: Path) -> list[str]:
        value = self.config.benchmark
        conflicting = sorted(
            token
            for token in (*value.command, *value.extra_args)
            if any(
                token == flag or token.startswith(f"{flag}=") for flag in MANAGED_FLAGS
            )
        )
        if conflicting:
            raise BenchmarkError(
                "these benchmark flags are managed by lmcat and cannot appear in "
                f"command or extra_args: {', '.join(conflicting)}"
            )
        command = [
            *value.command,
            "--num-users",
            str(value.num_users),
            "--num-rounds",
            str(value.num_rounds),
            "--qps",
            str(value.qps),
            "--shared-system-prompt",
            str(value.shared_system_prompt),
            "--user-history-prompt",
            str(value.user_history_prompt),
            "--answer-len",
            str(value.answer_len),
            "--model",
            value.model,
            "--base-url",
            value.base_url,
            "--log-interval",
            str(value.log_interval),
            "--output",
            str(output),
        ]
        if value.time is not None:
            command.extend(["--time", str(value.time)])
        command.extend(value.extra_args)
        return command

    def source_commit(self) -> str | None:
        repository = self.config.benchmark.source_repository
        if repository is None:
            return None
        try:
            result = subprocess.run(
                ["git", "-C", str(repository), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return None
        commit = result.stdout.strip()
        return commit or None

    @staticmethod
    def summarize(path: Path) -> BenchmarkMetrics:
        required = {
            "prompt_tokens",
            "generation_tokens",
            "ttft",
            "generation_time",
            "launch_time",
            "finish_time",
        }
        try:
            with path.open(newline="", encoding="utf-8") as stream:
                reader = csv.DictReader(stream)
                if reader.fieldnames is None or not required.issubset(
                    reader.fieldnames
                ):
                    missing = sorted(required.difference(reader.fieldnames or ()))
                    raise BenchmarkError(
                        f"benchmark CSV is missing columns: {', '.join(missing)}"
                    )
                rows = list(reader)
        except OSError as exc:
            raise BenchmarkError(f"cannot read benchmark CSV {path}: {exc}") from exc
        if not rows:
            raise BenchmarkError(
                f"benchmark CSV contains no completed requests: {path}"
            )
        try:
            prompt_tokens = [float(row["prompt_tokens"]) for row in rows]
            generation_tokens = [float(row["generation_tokens"]) for row in rows]
            ttfts = [float(row["ttft"]) for row in rows]
            generation_times = [float(row["generation_time"]) for row in rows]
            launch_times = [float(row["launch_time"]) for row in rows]
            finish_times = [float(row["finish_time"]) for row in rows]
        except (TypeError, ValueError) as exc:
            raise BenchmarkError(
                f"benchmark CSV contains invalid numbers: {path}"
            ) from exc
        duration = max(finish_times) - min(launch_times)
        if duration <= 0 or any(value <= 0 for value in generation_times):
            raise BenchmarkError("benchmark CSV contains non-positive durations")
        return BenchmarkMetrics(
            total_requests=len(rows),
            actual_qps=len(rows) / duration,
            input_tokens_per_second=sum(prompt_tokens) / duration,
            output_tokens_per_second=sum(generation_tokens) / duration,
            average_generation_throughput=fmean(
                tokens / seconds
                for tokens, seconds in zip(
                    generation_tokens, generation_times, strict=True
                )
            ),
            average_ttft=fmean(ttfts),
            average_tpot_ms=fmean(
                seconds / max(tokens - 1, 1) * 1000
                for tokens, seconds in zip(
                    generation_tokens, generation_times, strict=True
                )
            ),
        )

    def _artifact_paths(self) -> tuple[Path, Path]:
        directory = self.config.home / "artifacts"
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        suffix = uuid.uuid4().hex[:8]
        stem = f"multi-round-qa-{timestamp}-{suffix}"
        return directory / f"{stem}.csv", directory / f"{stem}.log"

    def _remote_target(self, exec_env: ExecEnv | None) -> _RemoteTarget | None:
        if exec_env is None or exec_env.kind == "local":
            return None
        token = uuid.uuid4().hex[:12]
        return _RemoteTarget(
            env=exec_env,
            remote_csv=f"/tmp/lmcat/{token}.csv",
            pid_file=f"/tmp/lmcat/{token}.pid",
        )

    def _publish_remote(self, remote: _RemoteTarget) -> None:
        pid = self.executor.read_pid(remote.env, remote.pid_file)
        if pid is None:
            return
        self.executor.publish(
            self.config.home,
            RemoteWorkload(
                exec_env=remote.env.ref,
                pid=pid,
                user=remote.env.user,
                host=remote.env.host,
                container=remote.env.container,
                ssh_port=remote.env.ssh_port,
                pid_file=remote.pid_file,
                csv_path=remote.remote_csv,
            ),
        )

    def run(
        self,
        *,
        source_commit: str | None = None,
        record: bool = True,
        managed_session: bool = False,
        exec_env: ExecEnv | None = None,
    ) -> BenchmarkMetrics:
        csv_path, log_path = self._artifact_paths()
        benchmark_command = self.build_command(csv_path)
        remote = self._remote_target(exec_env)
        command = (
            _retarget_output(benchmark_command, remote.remote_csv)
            if remote is not None
            else benchmark_command
        )
        lmcache_version = detect_lmcache_version(self.config)
        start = RunStart(
            benchmark=self.kind,
            model=self.config.benchmark.model,
            base_url=self.config.benchmark.base_url,
            parameters=self.parameters(),
            config_path=str(self.config.path),
            source_commit=source_commit or self.source_commit(),
            lmcache_version=lmcache_version,
            vllm_command=list(self.config.vllm.command),
            vllm_env=dict(self.config.vllm.env),
            benchmark_command=command,
        )
        run_id = (
            self.repository.start_run(
                start, csv_path=str(csv_path), log_path=str(log_path)
            )
            if record
            else None
        )
        process: subprocess.Popen[str] | None = None
        try:
            with (
                _termination_handlers(),
                log_path.open("w", encoding="utf-8") as log,
            ):
                if remote is None:
                    process = subprocess.Popen(
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                        start_new_session=not managed_session,
                    )
                else:
                    process = self.executor.open_remote(
                        remote.env,
                        command,
                        pid_file=remote.pid_file,
                        start_new_session=not managed_session,
                    )
                    self._publish_remote(remote)
                assert process.stdout is not None
                for line in process.stdout:
                    log.write(line)
                    log.flush()
                    print(line, end="")
                return_code = process.wait()
            if return_code != 0:
                raise BenchmarkError(
                    f"benchmark exited with code {return_code}; inspect {log_path}"
                )
            if remote is not None:
                self.executor.fetch(remote.env, remote.remote_csv, csv_path)
            metrics = self.summarize(csv_path)
            if run_id is not None:
                self.repository.finish_run(run_id, metrics)
            return metrics
        except KeyboardInterrupt:
            if process is not None and process.poll() is None and not managed_session:
                terminate_process_group(process)
            message = f"benchmark interrupted; inspect {log_path}"
            if run_id is not None:
                self.repository.fail_run(run_id, message)
            raise
        except _TerminationSignal as exc:
            if process is not None and process.poll() is None and not managed_session:
                terminate_process_group(process)
            signal_name = signal.Signals(exc.signum).name
            message = f"benchmark interrupted by {signal_name}; inspect {log_path}"
            if run_id is not None:
                self.repository.fail_run(run_id, message)
            raise BenchmarkError(message) from exc
        except (BenchmarkError, ExecError, OSError) as exc:
            message = str(exc)
            if run_id is not None:
                self.repository.fail_run(run_id, message)
            if isinstance(exc, BenchmarkError):
                raise
            if isinstance(exc, ExecError):
                raise BenchmarkError(str(exc)) from exc
            raise BenchmarkError(f"failed to start benchmark: {exc}") from exc
        finally:
            if remote is not None:
                if process is not None and process.poll() is None:
                    with suppress(BenchmarkError, ExecError):
                        self.executor.stop_published(self.config.home, remote.env.ref)
                    _stop_attached(process, managed_session=managed_session)
                else:
                    self.executor.clear_published(self.config.home, remote.env.ref)
            if (
                process is not None
                and remote is None
                and not managed_session
                and process_group_belongs_to_session(process.pid, process.pid)
            ):
                terminate_process_group(process)


def create_runner(config: Config, repository: ResultRepository) -> BenchmarkRunner:
    """Create the configured benchmark runner through the public registry."""
    return MultiRoundQARunner.for_config(config, repository)


def print_metrics(metrics: BenchmarkMetrics) -> None:
    """Render a compact plain-text summary usable in terminals and logs."""
    print(f"Requests: {metrics.total_requests}", file=sys.stdout)
    print(f"Actual QPS: {metrics.actual_qps:.4f}", file=sys.stdout)
    print(f"Input tokens/s: {metrics.input_tokens_per_second:.4f}", file=sys.stdout)
    print(f"Output tokens/s: {metrics.output_tokens_per_second:.4f}", file=sys.stdout)
    print(f"Average TTFT: {metrics.average_ttft:.4f}s", file=sys.stdout)
    print(f"Average TPOT: {metrics.average_tpot_ms:.4f}ms/token", file=sys.stdout)
