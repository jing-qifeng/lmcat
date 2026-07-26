from __future__ import annotations

import csv
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from lmcat.benchmark import BenchmarkError, MultiRoundQARunner
from lmcat.config import BenchmarkConfig, Config, VLLMConfig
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
