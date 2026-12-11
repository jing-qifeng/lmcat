"""Detached worker entry points used by lmcat process managers."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from dataclasses import replace
from pathlib import Path

from lmcat.benchmark import BenchmarkError, create_runner
from lmcat.cases import CaseError, apply_case, resolve_case
from lmcat.config import ConfigError, load_config
from lmcat.demo import results_database
from lmcat.execenv import ExecEnvError, resolve_exec_env
from lmcat.executor import ExecError
from lmcat.process import ProcessError, VLLMProcessManager
from lmcat.results import ResultRepository
from lmcat.serve_process import ServeProcessManager
from lmcat.web import WebServer, WebServerError
from lmcat.web_process import WebProcessManager


def benchmark_worker_command(
    config_path: Path,
    *,
    mode: str,
    benchmark: str | None = None,
    duration: int | None = None,
    exec_env: str | None = None,
    case: str | None = None,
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
    if exec_env is not None:
        command.extend(["--exec-env", exec_env])
    if case is not None:
        command.extend(["--case", case])
    return command


def web_worker_command(config_path: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "lmcat.worker",
        "web",
        "--config",
        str(config_path),
    ]


def serve_worker_command(
    config_path: Path, *, once: bool, now: bool = False
) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "lmcat.worker",
        "serve",
        "--config",
        str(config_path),
    ]
    if once:
        command.append("--once")
    if now:
        command.append("--now")
    return command


def run_benchmark_worker(
    config_path: Path,
    *,
    mode: str,
    benchmark: str | None,
    duration: int | None = None,
    exec_env: str | None = None,
    case: str | None = None,
) -> int:
    try:
        config = load_config(config_path)
        env = resolve_exec_env(config.home, exec_env, require_enabled=True)
        selected = resolve_case(config.home, case)
        if selected is not None:
            config = apply_case(config, selected)
        if benchmark is not None:
            config = replace(
                config, benchmark=replace(config.benchmark, kind=benchmark)
            )
        if duration is not None:
            config = replace(config, benchmark=replace(config.benchmark, time=duration))
        if mode == "busy":
            config = replace(config, benchmark=replace(config.benchmark, time=None))
            if env.kind == "local":
                vllm = VLLMProcessManager(config.home)
                status = vllm.status(config.vllm)
                if not status.endpoint_ready:
                    if status.process_alive:
                        vllm.wait_until_ready(
                            config.vllm, timeout=config.vllm.startup_timeout
                        )
                    else:
                        vllm.start(config.vllm, wait=True)
        repository = ResultRepository(results_database(config.home))
        create_runner(config, repository).run(
            record=mode != "busy",
            managed_session=True,
            exec_env=env,
        )
        return 0
    except (
        BenchmarkError,
        CaseError,
        ConfigError,
        ExecEnvError,
        ExecError,
        ProcessError,
        RuntimeError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr, flush=True)
        return 1


def run_web_worker(config_path: Path) -> int:
    shutdown = threading.Event()
    exit_code = 0
    web: WebServer | None = None

    def request_shutdown(_signum, _frame) -> None:
        shutdown.set()

    previous = signal.signal(signal.SIGTERM, request_shutdown)
    manager = WebProcessManager(config_path.expanduser().resolve().parent)
    try:
        config = load_config(config_path)
        web = WebServer(config.home, host=config.web.host, port=config.web.port)
        web.start()
        print(
            f"Site listening on http://{config.web.host}:{config.web.port}",
            flush=True,
        )
        shutdown.wait()
    except (ConfigError, WebServerError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr, flush=True)
        exit_code = 1
    finally:
        signal.signal(signal.SIGTERM, previous)
        if web is not None and web.thread.ident is not None:
            try:
                web.stop()
            except WebServerError as exc:
                print(f"Error: {exc}", file=sys.stderr, flush=True)
                exit_code = 1
        manager.clear_current_process()
    return exit_code


def run_serve_worker(config_path: Path, *, once: bool, now: bool = False) -> int:
    from lmcat.service import DailyService, ServiceError

    shutdown = threading.Event()
    exit_code = 0

    def request_shutdown(_signum, _frame) -> None:
        shutdown.set()

    previous = signal.signal(signal.SIGTERM, request_shutdown)
    manager = ServeProcessManager(config_path.expanduser().resolve().parent)
    try:
        config = load_config(config_path)
        service = DailyService(config)
        if once:
            print("Starting one daily test cycle.", flush=True)
            service.run_cycle()
        else:
            if now:
                print("Starting one daily test cycle now.", flush=True)
                try:
                    service.run_cycle()
                except ServiceError as exc:
                    print(
                        f"Error: immediate daily cycle failed: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
            print(
                f"Scheduler started for {config.serve.schedule} local time.",
                flush=True,
            )
            service.run_forever(shutdown_event=shutdown)
    except (
        BenchmarkError,
        ConfigError,
        ProcessError,
        ServiceError,
        RuntimeError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr, flush=True)
        exit_code = 1
    finally:
        signal.signal(signal.SIGTERM, previous)
        manager.clear_current_process()
    return exit_code


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="worker", required=True)
    benchmark_parser = subparsers.add_parser("benchmark")
    benchmark_parser.add_argument("--config", type=Path, required=True)
    benchmark_parser.add_argument("--mode", choices=("finite", "busy"), required=True)
    benchmark_parser.add_argument("--benchmark")
    benchmark_parser.add_argument("--duration", type=int)
    benchmark_parser.add_argument("--exec-env")
    benchmark_parser.add_argument("--case")
    serve_parser = subparsers.add_parser("serve")
    serve_parser.add_argument("--config", type=Path, required=True)
    serve_mode = serve_parser.add_mutually_exclusive_group()
    serve_mode.add_argument("--once", action="store_true")
    serve_mode.add_argument("--now", action="store_true")
    web_parser = subparsers.add_parser("web")
    web_parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    if args.worker == "benchmark":
        code = run_benchmark_worker(
            args.config,
            mode=args.mode,
            benchmark=args.benchmark,
            duration=args.duration,
            exec_env=args.exec_env,
            case=args.case,
        )
    elif args.worker == "web":
        code = run_web_worker(args.config)
    else:
        code = run_serve_worker(args.config, once=args.once, now=args.now)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
