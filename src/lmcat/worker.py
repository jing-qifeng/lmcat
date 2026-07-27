"""Detached worker entry points used by lmcat process managers."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from lmcat.benchmark import BenchmarkError, create_runner
from lmcat.config import ConfigError, load_config
from lmcat.process import ProcessError, VLLMProcessManager
from lmcat.results import ResultRepository


def benchmark_worker_command(
    config_path: Path,
    *,
    mode: str,
    benchmark: str | None = None,
    duration: int | None = None,
) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "lmcat.worker",
        "benchmark",
        "--config",
        str(config_path),
        "--mode",
        mode,
    ]
    if benchmark is not None:
        command.extend(["--benchmark", benchmark])
    if duration is not None:
        command.extend(["--duration", str(duration)])
    return command


def run_benchmark_worker(
    config_path: Path,
    *,
    mode: str,
    benchmark: str | None,
    duration: int | None = None,
) -> int:
    try:
        config = load_config(config_path)
        if benchmark is not None:
            config = replace(
                config, benchmark=replace(config.benchmark, kind=benchmark)
            )
        if duration is not None:
            config = replace(config, benchmark=replace(config.benchmark, time=duration))
        if mode == "busy":
            config = replace(config, benchmark=replace(config.benchmark, time=None))
            vllm = VLLMProcessManager(config.home)
            status = vllm.status(config.vllm)
            if not status.endpoint_ready:
                if status.process_alive:
                    vllm.wait_until_ready(
                        config.vllm, timeout=config.vllm.startup_timeout
                    )
                else:
                    vllm.start(config.vllm, wait=True)
        repository = ResultRepository(config.home / "lmcat.db")
        create_runner(config, repository).run(
            record=mode != "busy", managed_session=True
        )
        return 0
    except (BenchmarkError, ConfigError, ProcessError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr, flush=True)
        return 1


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="worker", required=True)
    benchmark_parser = subparsers.add_parser("benchmark")
    benchmark_parser.add_argument("--config", type=Path, required=True)
    benchmark_parser.add_argument("--mode", choices=("finite", "busy"), required=True)
    benchmark_parser.add_argument("--benchmark")
    benchmark_parser.add_argument("--duration", type=int)
    args = parser.parse_args()
    raise SystemExit(
        run_benchmark_worker(
            args.config,
            mode=args.mode,
            benchmark=args.benchmark,
            duration=args.duration,
        )
    )


if __name__ == "__main__":
    main()
