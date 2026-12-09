"""The lmcat command-line interface."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from lmcat.bench_process import BenchmarkProcessError, BenchmarkProcessManager
from lmcat.benchmark import BenchmarkError, create_runner, print_metrics
from lmcat.config import Config, ConfigError, initialize_home, load_config
from lmcat.paths import get_home
from lmcat.process import ProcessError, VLLMProcessManager
from lmcat.results import ResultRepository
from lmcat.serve_process import ServeProcessError, ServeProcessManager
from lmcat.web import web_is_healthy
from lmcat.worker import benchmark_worker_command, serve_worker_command

app = typer.Typer(
    name="lmcat",
    help="Run repeatable LMCache-Ascend tests on Linux.",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
)
vllm_app = typer.Typer(help="Manage the configured background vLLM service.")
serve_app = typer.Typer(help="Manage the background daily test scheduler.")
bench_app = typer.Typer(
    help="Run one managed background benchmark.",
    invoke_without_command=True,
    no_args_is_help=False,
)
res_app = typer.Typer(
    help="List or export benchmark results.", invoke_without_command=True
)
app.add_typer(vllm_app, name="vllm")
app.add_typer(serve_app, name="serve")
app.add_typer(bench_app, name="bench")
app.add_typer(res_app, name="res")

# Keep the summary table useful even when output is captured without a real TTY.
console = Console(width=160)

RESULT_COLUMN_HEADINGS = {
    "actual_qps": "actual_qps (req/s)",
    "average_ttft": "average_ttft (s)",
}


@dataclass
class CLIContext:
    config_path: Path | None


@app.callback()
def root(
    ctx: typer.Context,
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="Use this config.yaml instead of $LMCAT_HOME/config.yaml.",
            dir_okay=False,
            resolve_path=True,
        ),
    ] = None,
) -> None:
    """Select the configuration shared by this command invocation."""
    ctx.obj = CLIContext(config_path=config)


def _fail(message: str, *, code: int = 2) -> None:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code)


def _config(ctx: typer.Context) -> Config:
    context: CLIContext = ctx.find_root().obj
    try:
        return load_config(context.config_path)
    except ConfigError as exc:
        _fail(str(exc))


def _repository(config: Config) -> ResultRepository:
    return ResultRepository(config.home / "lmcat.db")


@app.command("init")
def init_command() -> None:
    """Create $LMCAT_HOME/config.yaml and the runtime directory layout."""
    try:
        path = initialize_home(get_home())
    except ConfigError as exc:
        _fail(str(exc))
    typer.echo(f"Created {path}")
    typer.echo("Edit the vLLM and benchmark settings before running lmcat.")


def _start_serve(ctx: typer.Context, *, once: bool, now: bool = False) -> None:
    config = _config(ctx)
    manager = ServeProcessManager(config.home)
    mode = "once" if once else "now" if now else "scheduler"
    command = serve_worker_command(config.path, once=once, now=now)
    try:
        state = manager.start(command, schedule=config.serve.schedule, mode=mode)
    except ServeProcessError as exc:
        _fail(str(exc), code=1)
    action = "one-cycle launch" if once else "launch"
    typer.echo(f"lmcat serve {action} triggered successfully.")
    typer.echo(f"PID: {state.pid}")
    typer.echo(f"Mode: {mode}")
    typer.echo(f"Schedule: {config.serve.schedule} local time")
    if not once:
        typer.echo(f"Web: http://{config.serve.web_host}:{config.serve.web_port}")
    typer.echo(f"Log: {manager.log_path}")
    typer.echo("\nCheck progress:")
    typer.echo("  lmcat serve status")
    typer.echo("  lmcat serve logs -f")


@serve_app.command("start")
def serve_start(ctx: typer.Context) -> None:
    """Trigger the daily scheduler in the background and return."""
    _start_serve(ctx, once=False)


@serve_app.command("once")
def serve_once(ctx: typer.Context) -> None:
    """Trigger one daily cycle in the background and return."""
    _start_serve(ctx, once=True)


@serve_app.command("now")
def serve_now(ctx: typer.Context) -> None:
    """Run a cycle now, then continue with the daily scheduler."""
    _start_serve(ctx, once=False, now=True)


def _print_serve_status(ctx: typer.Context) -> None:
    config = _config(ctx)
    try:
        status = ServeProcessManager(config.home).status()
    except ServeProcessError as exc:
        _fail(str(exc), code=1)
    table = Table(title="lmcat serve status", show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")
    table.add_row("State", status.state)
    table.add_row("PID", str(status.pid) if status.pid is not None else "-")
    table.add_row("Mode", status.mode or "-")
    table.add_row("Schedule", status.schedule or config.serve.schedule)
    table.add_row("Started at", status.started_at or "-")
    table.add_row("Daily cycle", "active" if status.cycle_active else "idle")
    web_enabled = status.mode in {"scheduler", "now"} and status.state != "stopped"
    if web_enabled:
        healthy = web_is_healthy(config.serve.web_host, config.serve.web_port)
        health = "healthy" if healthy else "unhealthy"
    else:
        health = "not running"
    table.add_row("Web bind", f"http://{config.serve.web_host}:{config.serve.web_port}")
    table.add_row("Web health", health)
    console.print(table)


@app.command("status")
def status(ctx: typer.Context) -> None:
    """Show daily scheduler and dashboard health."""
    _print_serve_status(ctx)


@serve_app.command("status")
def serve_status(ctx: typer.Context) -> None:
    """Show scheduler, daily-cycle, and dashboard state."""
    _print_serve_status(ctx)


@serve_app.command("stop")
def serve_stop(ctx: typer.Context) -> None:
    """Trigger a graceful scheduler stop and return immediately."""
    config = _config(ctx)
    try:
        status = ServeProcessManager(config.home).stop()
    except ServeProcessError as exc:
        _fail(str(exc), code=1)
    if status.state == "stopped":
        typer.echo("lmcat serve is already stopped.")
        return
    typer.echo("lmcat serve stop triggered successfully.")
    if status.cycle_active:
        typer.echo("The current daily cycle will finish before the dashboard stops.")
    typer.echo("Check progress with: lmcat serve status")


@serve_app.command("logs")
def serve_logs(
    ctx: typer.Context,
    lines: Annotated[
        int, typer.Option("--lines", "-n", min=1, help="Number of recent lines.")
    ] = 100,
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Keep printing appended log lines.")
    ] = False,
) -> None:
    """Print scheduler and daily-cycle logs captured by lmcat."""
    config = _config(ctx)
    manager = ServeProcessManager(config.home)
    try:
        typer.echo(manager.read_logs(lines=lines), nl=False)
    except ServeProcessError as exc:
        _fail(str(exc), code=1)
    if not follow:
        return
    try:
        with manager.log_path.open(encoding="utf-8", errors="replace") as stream:
            stream.seek(0, 2)
            while True:
                line = stream.readline()
                if line:
                    typer.echo(line, nl=False)
                else:
                    time.sleep(0.25)
    except FileNotFoundError:
        _fail(f"log file does not exist: {manager.log_path}", code=1)
    except KeyboardInterrupt:
        return


@vllm_app.command("start")
def vllm_start(
    ctx: typer.Context,
    wait: Annotated[
        bool,
        typer.Option(
            "--wait",
            help="Wait for the configured HTTP endpoint to become ready.",
        ),
    ] = False,
) -> None:
    """Trigger vLLM in the background and return after recording its process."""
    config = _config(ctx)
    manager = VLLMProcessManager(config.home)
    try:
        state = manager.start(config.vllm, wait=wait)
    except ProcessError as exc:
        _fail(str(exc), code=1)
    _print_vllm_launch(
        action="launch",
        state=state,
        config=config,
        log_path=manager.log_path,
        wait=wait,
    )


def _print_vllm_launch(
    *,
    action: str,
    state,
    config: Config,
    log_path: Path,
    wait: bool,
) -> None:
    typer.echo(f"vLLM {action} triggered successfully.")
    typer.echo(f"PID: {state.pid}")
    typer.echo(f"State: {'ready' if wait else 'starting'}")
    typer.echo(f"Log: {log_path}")
    if wait:
        typer.echo(f"Ready: {config.vllm.health_url}")
    typer.echo("\nCheck progress:")
    typer.echo("  lmcat vllm status")
    typer.echo("  lmcat vllm logs -f")


@vllm_app.command("status")
def vllm_status(ctx: typer.Context) -> None:
    """Show owned-process and HTTP-readiness state for vLLM."""
    config = _config(ctx)
    manager = VLLMProcessManager(config.home)
    try:
        status = manager.status(config.vllm)
    except ProcessError as exc:
        _fail(str(exc), code=1)
    table = Table(title="vLLM status", show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")
    table.add_row("State", status.state)
    table.add_row("PID", str(status.pid) if status.pid is not None else "-")
    table.add_row("Process alive", "yes" if status.process_alive else "no")
    table.add_row("Endpoint ready", "yes" if status.endpoint_ready else "no")
    table.add_row("Health URL", config.vllm.health_url)
    table.add_row("Started at", status.started_at or "-")
    console.print(table)


@vllm_app.command("logs")
def vllm_logs(
    ctx: typer.Context,
    lines: Annotated[
        int, typer.Option("--lines", "-n", min=1, help="Number of recent lines.")
    ] = 100,
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Keep printing appended log lines.")
    ] = False,
) -> None:
    """Print vLLM stdout/stderr captured by lmcat."""
    config = _config(ctx)
    manager = VLLMProcessManager(config.home)
    try:
        typer.echo(manager.read_logs(lines=lines), nl=False)
    except ProcessError as exc:
        _fail(str(exc))
    if not follow:
        return
    try:
        with manager.log_path.open(encoding="utf-8", errors="replace") as stream:
            stream.seek(0, 2)
            while True:
                line = stream.readline()
                if line:
                    typer.echo(line, nl=False)
                else:
                    time.sleep(0.25)
    except FileNotFoundError:
        _fail(f"log file does not exist: {manager.log_path}", code=1)
    except KeyboardInterrupt:
        return


@vllm_app.command("stop")
def vllm_stop(
    ctx: typer.Context,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Send SIGKILL only if the graceful stop timeout expires.",
        ),
    ] = False,
) -> None:
    """Stop only the vLLM process whose identity was recorded by lmcat."""
    config = _config(ctx)
    manager = VLLMProcessManager(config.home)
    try:
        manager.stop(timeout=config.vllm.stop_timeout, force=force)
    except ProcessError as exc:
        _fail(str(exc), code=1)
    typer.echo("vLLM stopped")


@vllm_app.command("restart")
def vllm_restart(
    ctx: typer.Context,
    wait: Annotated[
        bool,
        typer.Option(
            "--wait",
            help="Wait for the configured HTTP endpoint to become ready.",
        ),
    ] = False,
) -> None:
    """Gracefully stop vLLM, trigger a replacement, and return."""
    config = _config(ctx)
    manager = VLLMProcessManager(config.home)
    try:
        manager.stop(timeout=config.vllm.stop_timeout)
        state = manager.start(config.vllm, wait=wait)
    except ProcessError as exc:
        _fail(str(exc), code=1)
    _print_vllm_launch(
        action="restart",
        state=state,
        config=config,
        log_path=manager.log_path,
        wait=wait,
    )


def _run_benchmark(config: Config) -> None:
    """Run synchronously inside an internal worker or daily service."""
    repository = _repository(config)
    try:
        metrics = create_runner(config, repository).run()
    except BenchmarkError as exc:
        _fail(str(exc), code=1)
    print_metrics(metrics)


def _start_managed_benchmark(
    config: Config, *, mode: str, benchmark: str | None = None
) -> None:
    manager = BenchmarkProcessManager(config.home)
    command = benchmark_worker_command(config.path, mode=mode, benchmark=benchmark)
    try:
        state = manager.start(command, mode=mode)
    except BenchmarkProcessError as exc:
        _fail(str(exc), code=1)
    typer.echo("Benchmark launch triggered successfully.")
    typer.echo(f"PID: {state.pid}")
    typer.echo("Stop it with:")
    typer.echo("  lmcat bench stop")


@bench_app.callback()
def bench_default(ctx: typer.Context) -> None:
    """Start one configured benchmark in the background."""
    if ctx.invoked_subcommand is None:
        _start_managed_benchmark(_config(ctx), mode="finite")


@bench_app.command("run")
def bench_run(
    ctx: typer.Context,
    benchmark: Annotated[
        str | None,
        typer.Argument(
            help="Runner name; defaults to benchmark.kind from config.yaml."
        ),
    ] = None,
) -> None:
    """Compatibility alias for starting one background benchmark."""
    config = _config(ctx)
    _start_managed_benchmark(config, mode="finite", benchmark=benchmark)


@bench_app.command("stop")
def bench_stop(ctx: typer.Context) -> None:
    """Stop the single managed benchmark task, if present."""
    config = _config(ctx)
    try:
        BenchmarkProcessManager(config.home).stop()
    except BenchmarkProcessError as exc:
        _fail(str(exc), code=1)
    typer.echo("Benchmark stopped")


@vllm_app.command("busy")
def vllm_busy(
    ctx: typer.Context,
) -> None:
    """Trigger vLLM plus an unlimited background benchmark and return."""
    config = _config(ctx)
    manager = VLLMProcessManager(config.home)
    try:
        status = manager.status(config.vllm)
        if not status.endpoint_ready and not status.process_alive:
            manager.start(config.vllm, wait=False)
    except ProcessError as exc:
        _fail(str(exc), code=1)
    _start_managed_benchmark(config, mode="busy")


def _print_results(config: Config, *, full: bool, limit: int) -> None:
    try:
        rows = _repository(config).list_runs(full=full, limit=limit)
    except (RuntimeError, ValueError) as exc:
        _fail(str(exc), code=1)
    if not rows:
        typer.echo("No benchmark results.")
        return
    table = Table(title="Benchmark results")
    for heading in rows[0]:
        table.add_column(RESULT_COLUMN_HEADINGS.get(heading, heading))
    for row in rows:
        table.add_row(
            *(str(value) if value is not None else "-" for value in row.values())
        )
    console.print(table)


@res_app.callback()
def res_list(
    ctx: typer.Context,
    full: Annotated[
        bool, typer.Option("--full", help="Show every stored field.")
    ] = False,
    limit: Annotated[
        int, typer.Option("--limit", min=1, help="Maximum number of newest rows.")
    ] = 50,
) -> None:
    """List recent benchmark runs when no result subcommand is supplied."""
    if ctx.invoked_subcommand is None:
        _print_results(_config(ctx), full=full, limit=limit)


@res_app.command("xlsx")
def res_xlsx(
    ctx: typer.Context,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination; defaults to ./lmcat-results-TIMESTAMP.xlsx.",
            dir_okay=False,
        ),
    ] = None,
) -> None:
    """Export all benchmark rows to an Excel workbook."""
    config = _config(ctx)
    if output is None:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output = Path.cwd() / f"lmcat-results-{timestamp}.xlsx"
    try:
        path = _repository(config).export_xlsx(output)
    except (OSError, RuntimeError) as exc:
        _fail(str(exc), code=1)
    typer.echo(f"Exported {path}")


@res_app.command("csv")
def res_csv(
    ctx: typer.Context,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Destination; defaults to ./lmcat-results-TIMESTAMP.csv.",
            dir_okay=False,
        ),
    ] = None,
) -> None:
    """Export all benchmark rows to a CSV file."""
    config = _config(ctx)
    if output is None:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output = Path.cwd() / f"lmcat-results-{timestamp}.csv"
    try:
        path = _repository(config).export_csv(output)
    except (OSError, RuntimeError) as exc:
        _fail(str(exc), code=1)
    typer.echo(f"Exported {path}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
