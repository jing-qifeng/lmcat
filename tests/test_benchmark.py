from __future__ import annotations

import csv
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from lmcat.benchmark import (
    BenchmarkError,
    MultiRoundQARunner,
    terminate_process_group,
)
from lmcat.config import BenchmarkConfig, Config, VLLMConfig
from lmcat.execenv import parse_exec_env
from lmcat.results import ResultRepository


@pytest.fixture
def benchmark_config() -> BenchmarkConfig:
    return BenchmarkConfig(
        kind="multi-round-qa",
        command=("python3", "/opt/LMCache/multi-round-qa.py"),
        num_users=100,
        num_rounds=20,
        qps=0.5,
        shared_system_prompt=1000,
        user_history_prompt=500,
        answer_len=500,
        model="Qwen3-32B",
        base_url="http://127.0.0.1:8055/v1",
        time=3600,
        log_interval=30,
        extra_args=("--disable-ramp-up",),
    )


@pytest.fixture
def runner(tmp_path: Path, benchmark_config: BenchmarkConfig) -> MultiRoundQARunner:
    config_path = tmp_path / "config.yaml"
    config_path.touch()
    config = Config(
        path=config_path,
        home=tmp_path,
        vllm=VLLMConfig(
            command=("vllm",),
            env={},
            health_url="http://127.0.0.1:8055/v1/models",
            startup_timeout=1,
            stop_timeout=1,
        ),
        benchmark=benchmark_config,
    )
    return MultiRoundQARunner(config, ResultRepository(tmp_path / "lmcat.db"))


def test_multi_round_command_maps_config_to_official_flags(
    runner: MultiRoundQARunner, tmp_path: Path
):
    output = tmp_path / "summary.csv"

    command = runner.build_command(output)

    assert command[:2] == ["python3", "/opt/LMCache/multi-round-qa.py"]
    assert command[command.index("--num-users") + 1] == "100"
    assert command[command.index("--qps") + 1] == "0.5"
    assert command[command.index("--output") + 1] == str(output)
    assert command[command.index("--time") + 1] == "3600"
    assert command[-1] == "--disable-ramp-up"


def test_csv_is_normalized(runner: MultiRoundQARunner, tmp_path: Path):
    path = tmp_path / "summary.csv"
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "prompt_tokens",
                "generation_tokens",
                "ttft",
                "generation_time",
                "launch_time",
                "finish_time",
            ],
        )
        writer.writeheader()
        writer.writerows(
            [
                {
                    "prompt_tokens": 100,
                    "generation_tokens": 20,
                    "ttft": 0.1,
                    "generation_time": 2,
                    "launch_time": 10,
                    "finish_time": 12,
                },
                {
                    "prompt_tokens": 200,
                    "generation_tokens": 30,
                    "ttft": 0.2,
                    "generation_time": 3,
                    "launch_time": 11,
                    "finish_time": 14,
                },
            ]
        )

    metrics = runner.summarize(path)

    assert metrics.total_requests == 2
    assert metrics.actual_qps == pytest.approx(0.5)
    assert metrics.input_tokens_per_second == pytest.approx(75)
    assert metrics.output_tokens_per_second == pytest.approx(12.5)
    assert metrics.average_generation_throughput == pytest.approx(10)
    assert metrics.average_ttft == pytest.approx(0.15)
    assert metrics.average_tpot_ms == pytest.approx(((2 / 19) + (3 / 29)) / 2 * 1000)


def test_run_records_failure_and_log(
    runner: MultiRoundQARunner, benchmark_config: BenchmarkConfig, tmp_path: Path
):
    failing = tmp_path / "fail.py"
    failing.write_text(
        "import sys\nprint('benchmark exploded')\nraise SystemExit(7)\n",
        encoding="utf-8",
    )
    runner.config = replace(
        runner.config,
        benchmark=replace(
            benchmark_config,
            command=(sys.executable, str(failing)),
            time=None,
            extra_args=(),
        ),
    )

    with pytest.raises(BenchmarkError, match="code 7"):
        runner.run()

    row = runner.repository.list_runs(full=True)[0]
    assert row["status"] == "failed"
    assert "code 7" in row["error"]
    assert "benchmark exploded" in Path(row["log_path"]).read_text(encoding="utf-8")
    assert row["vllm_command"] == ["vllm"]
    assert row["vllm_env"] == {}
    assert row["benchmark_command"][0] == sys.executable
    assert row["benchmark_command"][1] == str(failing)


def test_run_records_lmcache_version(
    runner: MultiRoundQARunner,
    benchmark_config: BenchmarkConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    successful = tmp_path / "success.py"
    successful.write_text(
        (
            "import csv,sys\n"
            "p=sys.argv[sys.argv.index('--output')+1]\n"
            "w=csv.DictWriter(open(p,'w'),fieldnames=['prompt_tokens',"
            "'generation_tokens','ttft','generation_time','launch_time',"
            "'finish_time']);w.writeheader();w.writerow(dict(prompt_tokens=1,"
            "generation_tokens=2,ttft=.1,generation_time=.2,launch_time=0,"
            "finish_time=1))\n"
        ),
        encoding="utf-8",
    )
    runner.config = replace(
        runner.config,
        benchmark=replace(
            benchmark_config,
            command=(sys.executable, str(successful)),
            time=None,
            extra_args=(),
        ),
    )
    monkeypatch.setattr("lmcat.benchmark.package_version", lambda _name: "0.4.4")

    runner.run()

    row = runner.repository.list_runs(full=True)[0]
    assert row["lmcache_version"] == "0.4.4"


def test_run_on_exec_env_places_the_command_and_fetches_the_csv(
    runner: MultiRoundQARunner, tmp_path: Path
):
    class FakeExecutor:
        def __init__(self):
            self.command: list[str] | None = None
            self.published = None
            self.fetched: str | None = None
            self.cleared: str | None = None

        def open_remote(self, env, command, *, pid_file, start_new_session):
            self.env = env
            self.command = command
            self.pid_file = pid_file
            self.start_new_session = start_new_session
            return subprocess.Popen(
                [sys.executable, "-c", "print('ran remote')"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )

        def read_pid(self, _env, _pid_file):
            return 4242

        def publish(self, _home, workload):
            self.published = workload

        def fetch(self, _env, remote_path, local_path: Path):
            self.fetched = remote_path
            with local_path.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.DictWriter(
                    stream,
                    fieldnames=[
                        "prompt_tokens",
                        "generation_tokens",
                        "ttft",
                        "generation_time",
                        "launch_time",
                        "finish_time",
                    ],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "prompt_tokens": 1,
                        "generation_tokens": 2,
                        "ttft": 0.1,
                        "generation_time": 0.2,
                        "launch_time": 0,
                        "finish_time": 1,
                    }
                )

        def clear_published(self, _home, ref):
            self.cleared = ref

        def stop_published(self, _home, ref):
            raise AssertionError(f"stop should not run after a clean exit: {ref}")

    fake = FakeExecutor()
    runner.executor = fake
    env = parse_exec_env("root@10.0.0.8:box")

    metrics = runner.run(exec_env=env)

    assert metrics.total_requests == 1
    assert fake.command is not None
    output = fake.command[fake.command.index("--output") + 1]
    assert output.startswith("/tmp/lmcat/")
    assert output.endswith(".csv")
    assert fake.fetched == output
    assert fake.published is not None
    assert fake.published.pid == 4242
    assert fake.published.exec_env == "root@10.0.0.8:box"
    assert fake.published.container == "box"
    assert fake.cleared == env.ref
    assert fake.start_new_session is True
    row = runner.repository.list_runs(full=True)[0]
    assert "/tmp/lmcat/" in " ".join(row["benchmark_command"])
    assert "ran remote" in Path(row["log_path"]).read_text(encoding="utf-8")


def test_registry_rejects_unknown_benchmark(
    tmp_path: Path, benchmark_config: BenchmarkConfig
):
    config_path = tmp_path / "config.yaml"
    config_path.touch()
    config = Config(
        path=config_path,
        home=tmp_path,
        vllm=VLLMConfig(("vllm",), {}, "http://127.0.0.1:1", 1, 1),
        benchmark=replace(benchmark_config, kind="not-supported"),
    )

    with pytest.raises(BenchmarkError, match="unsupported benchmark"):
        MultiRoundQARunner.for_config(config, ResultRepository(tmp_path / "db.sqlite"))


@pytest.mark.parametrize(
    "extra_args",
    [
        ("--output", "/tmp/redirected.csv"),
        ("--qps=99",),
        ("--num-users", "1"),
    ],
)
def test_managed_flags_cannot_be_overridden(
    runner: MultiRoundQARunner,
    benchmark_config: BenchmarkConfig,
    tmp_path: Path,
    extra_args: tuple[str, ...],
):
    runner.config = replace(
        runner.config,
        benchmark=replace(benchmark_config, extra_args=extra_args),
    )

    with pytest.raises(BenchmarkError, match="managed by lmcat"):
        runner.build_command(tmp_path / "summary.csv")


def test_source_commit_is_discovered_from_configured_repository(
    runner: MultiRoundQARunner, benchmark_config: BenchmarkConfig, tmp_path: Path
):
    repository_path = tmp_path / "LMCache-Ascend"
    repository_path.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repository_path, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repository_path,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=repository_path,
        check=True,
    )
    (repository_path / "README").write_text("test", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=repository_path, check=True)
    subprocess.run(["git", "commit", "-qm", "test"], cwd=repository_path, check=True)
    expected = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    runner.config = replace(
        runner.config,
        benchmark=replace(benchmark_config, source_repository=repository_path),
    )

    assert runner.source_commit() == expected


def test_process_group_cleanup_escalates_without_hanging():
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import signal,time;"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
                "time.sleep(30)"
            ),
        ],
        start_new_session=True,
    )
    time.sleep(0.05)
    started = time.monotonic()

    terminate_process_group(process, timeout=0.1)

    assert time.monotonic() - started < 2
    assert process.poll() is not None
    assert process.returncode == -signal.SIGKILL


def test_process_group_cleanup_kills_worker_after_leader_exits(tmp_path: Path):
    child_pid_path = tmp_path / "benchmark-worker.pid"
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
    process = subprocess.Popen([sys.executable, "-c", leader], start_new_session=True)
    for _ in range(40):
        if child_pid_path.exists():
            break
        time.sleep(0.05)
    child_pid = int(child_pid_path.read_text())

    terminate_process_group(process, timeout=0.1)

    for _ in range(40):
        try:
            import os

            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("benchmark worker survived process-group cleanup")
