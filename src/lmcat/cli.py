"""The lmcat command-line interface."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.console import Console
from rich.table import Table

from lmcat.bench_process import BenchmarkProcessError
from lmcat.benchmark import BenchmarkError, create_runner, print_metrics
from lmcat.cases import (
    CaseError,
    get_default_name,
    import_case,
    list_cases,
    remove_case,
    resolve_case_name,
    set_default_case,
    show_case,
    unset_default_case,
)
from lmcat.config import Config, ConfigError, initialize_home, load_config
from lmcat.demo import (
    DemoError,
    describe_hbm_snapshot,
    hbm_database,
    install_demo_databases,
    results_database,
    set_hbm_demo,
    set_results_demo,
)
from lmcat.execenv import (
    ExecEnvError,
    add_exec_env,
    list_exec_envs,
    probe_exec_env,
    remove_exec_env,
    show_exec_env,
)
from lmcat.hbmm import set_collection_enabled
from lmcat.paths import get_home
from lmcat.process import ProcessError, VLLMProcessManager
from lmcat.results import ResultRepository
from lmcat.runs import list_tests, read_test_log, start_test, stop_test, test_log_path
from lmcat.serve_process import ServeProcessError, ServeProcessManager
from lmcat.web import web_is_healthy
from lmcat.web_process import WebProcessError, WebProcessManager
from lmcat.worker import serve_worker_command, web_worker_command

app = typer.Typer(
    name="lmcat",
    help="Run repeatable LMCache-Ascend tests on Linux.",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
)
vllm_app = typer.Typer(help="Manage the configured background vLLM service.")
serve_app = typer.Typer(help="Manage the background daily test scheduler.")
web_app = typer.Typer(help="Manage the lmcat site.")
bench_app = typer.Typer(
    help="Choose a YAML benchmark case and run it in the background.",
    invoke_without_command=True,
    no_args_is_help=False,
)
res_app = typer.Typer(
    help="List or export benchmark results.", invoke_without_command=True
)
env_app = typer.Typer(help="Manage machines and containers that can run tests.")
hbmm_app = typer.Typer(help="Manage the HBM monitor.")
demo_app = typer.Typer(
    help="Point results or HBM at the packaged demo database.",
    no_args_is_help=True,
)
app.add_typer(vllm_app, name="vllm")
app.add_typer(serve_app, name="serve")
app.add_typer(web_app, name="web")
app.add_typer(bench_app, name="bench")
app.add_typer(res_app, name="res")
app.add_typer(env_app, name="env")
app.add_typer(hbmm_app, name="hbmm")
app.add_typer(demo_app, name="demo")

ExecEnvOption = Annotated[
    str | None,
    typer.Option(
        "--exec-env",
        help="Environment ref or alias. Defaults to local.",
    ),
]

# Keep the summary table useful even when output is captured without a real TTY.
# Height is set too: Rich ignores an explicit width on a dumb terminal unless both
# dimensions are fixed.
console = Console(width=160, height=48)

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
    return ResultRepository(results_database(config.home))


@hbmm_app.command("start")
def hbmm_start() -> None:
    """Turn HBM collection on. It is already on after install."""
    path = set_collection_enabled(get_home(), True)
    typer.echo("HBM collection is on.")
    typer.echo(f"State: {path}")
    typer.echo("A running lmcat web applies this within a few seconds.")


@hbmm_app.command("stop")
def hbmm_stop() -> None:
    """Turn HBM collection off. The site stays up."""
    path = set_collection_enabled(get_home(), False)
    typer.echo("HBM collection is off.")
    typer.echo(f"State: {path}")
    typer.echo("A running lmcat web applies this within a few seconds.")


@app.command("init")
def init_command() -> None:
    """Create $LMCAT_HOME/config.yaml and the runtime directory layout."""
    try:
        path = initialize_home(get_home())
        results_path, hbm_path = install_demo_databases(get_home())
    except (ConfigError, DemoError) as exc:
        _fail(str(exc))
    typer.echo(f"Created {path}")
    typer.echo(f"Demo results: {results_path}")
    typer.echo(f"Demo HBM: {hbm_path}")
    typer.echo("Edit the vLLM and benchmark settings before running lmcat.")


def _apply_demo_switch(kind: str, state: str) -> None:
    enabled = state == "on"
    home = get_home()
    try:
        if kind == "results":
            set_results_demo(home, enabled)
            path = results_database(home)
        else:
            set_hbm_demo(home, enabled)
            path = hbm_database(home)
    except DemoError as exc:
        _fail(str(exc))
    if kind == "results" and enabled:
        typer.echo("Results database is the demo snapshot.")
        typer.echo(f"Database: {path}")
        typer.echo("lmcat res, the site, and new benchmark runs use this file.")
    elif kind == "results":
        typer.echo("Results database is the live database.")
        typer.echo(f"Database: {path}")
    elif enabled:
        typer.echo("HBM database is the demo snapshot.")
        typer.echo(f"Database: {path}")
        typer.echo("The site reads this file. Collection does not write into it.")
        summary = describe_hbm_snapshot(path)
        if summary:
            typer.echo(summary)
    else:
        typer.echo("HBM database is the live database.")
        typer.echo(f"Database: {path}")
    typer.echo("Restart lmcat web to apply this to a running site.")


@demo_app.command("results")
def demo_results(
    state: Annotated[
        Literal["on", "off"],
        typer.Argument(help="on uses results-demo.db. off uses lmcat.db."),
    ],
) -> None:
    """Point benchmark results at the demo snapshot or the live database."""
    _apply_demo_switch("results", state)


@demo_app.command("hbm")
def demo_hbm(
    state: Annotated[
        Literal["on", "off"],
        typer.Argument(help="on uses hbm-demo.db. off uses hbmm/hbm.db."),
    ],
) -> None:
    """Point HBM samples at the demo snapshot or the live database."""
    _apply_demo_switch("hbm", state)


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
    console.print(table)


@app.command("status")
def status(ctx: typer.Context) -> None:
    """Show daily scheduler state."""
    _print_serve_status(ctx)


@serve_app.command("status")
def serve_status(ctx: typer.Context) -> None:
    """Show scheduler and daily-cycle state."""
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
        typer.echo("The current daily cycle will finish before the scheduler stops.")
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


@web_app.command("start")
def web_start(ctx: typer.Context) -> None:
    """Start the site in the background and return."""
    config = _config(ctx)
    manager = WebProcessManager(config.home)
    try:
        state = manager.start(web_worker_command(config.path))
    except WebProcessError as exc:
        _fail(str(exc), code=1)
    typer.echo("lmcat web launch triggered successfully.")
    typer.echo(f"PID: {state.pid}")
    typer.echo(f"Web: http://{config.web.host}:{config.web.port}")
    typer.echo(f"Log: {manager.log_path}")
    typer.echo("\nCheck progress:")
    typer.echo("  lmcat web status")
    typer.echo("  lmcat web logs -f")


@web_app.command("status")
def web_status(ctx: typer.Context) -> None:
    """Show whether the site process is up and answering."""
    config = _config(ctx)
    try:
        status = WebProcessManager(config.home).status()
    except WebProcessError as exc:
        _fail(str(exc), code=1)
    if status.state in {"running", "stopping"}:
        health = (
            "healthy"
            if web_is_healthy(config.web.host, config.web.port)
            else "unhealthy"
        )
    else:
        health = "not running"
    table = Table(title="lmcat web status", show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")
    table.add_row("State", status.state)
    table.add_row("PID", str(status.pid) if status.pid is not None else "-")
    table.add_row("Started at", status.started_at or "-")
    table.add_row("Web bind", f"http://{config.web.host}:{config.web.port}")
    table.add_row("Web health", health)
    console.print(table)


@web_app.command("stop")
def web_stop(ctx: typer.Context) -> None:
    """Trigger a graceful site stop and return immediately."""
    config = _config(ctx)
    try:
        status = WebProcessManager(config.home).stop()
    except WebProcessError as exc:
        _fail(str(exc), code=1)
    if status.state == "stopped":
        typer.echo("lmcat web is already stopped.")
        return
    typer.echo("lmcat web stop triggered successfully.")
    typer.echo("Check progress with: lmcat web status")


@web_app.command("logs")
def web_logs(
    ctx: typer.Context,
    lines: Annotated[
        int, typer.Option("--lines", "-n", min=1, help="Number of recent lines.")
    ] = 100,
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Keep printing appended log lines.")
    ] = False,
) -> None:
    """Print site logs captured by lmcat."""
    config = _config(ctx)
    manager = WebProcessManager(config.home)
    try:
        typer.echo(manager.read_logs(lines=lines), nl=False)
    except WebProcessError as exc:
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
    config: Config,
    *,
    mode: str,
    benchmark: str | None = None,
    exec_env: str | None = None,
    case: str | None = None,
) -> None:
    try:
        selected = resolve_case_name(config.home, case)
        state = start_test(
            config,
            mode=mode,
            benchmark=benchmark,
            exec_env=exec_env,
            case=selected,
        )
    except (BenchmarkProcessError, CaseError, ExecEnvError) as exc:
        _fail(str(exc), code=1)
    environment = getattr(state, "exec_env", None) or "local"
    typer.echo("Benchmark launch triggered successfully.")
    typer.echo(f"PID: {state.pid}")
    typer.echo(f"Case: {selected or 'config.yaml'}")
    typer.echo(f"Environment: {environment}")
    typer.echo("Stop it with:")
    if environment == "local":
        typer.echo("  lmcat bench stop")
    else:
        typer.echo(f"  lmcat bench stop --exec-env {environment}")


@bench_app.callback()
def bench_default(
    ctx: typer.Context,
    exec_env: ExecEnvOption = None,
) -> None:
    """Start the default benchmark case in the background."""
    if ctx.invoked_subcommand is None:
        _start_managed_benchmark(_config(ctx), mode="finite", exec_env=exec_env)


@bench_app.command("list")
def bench_list(ctx: typer.Context) -> None:
    """List built-in and user benchmark cases."""
    config = _config(ctx)
    try:
        cases = list_cases(config.home)
        default = get_default_name(config.home)
    except CaseError as exc:
        _fail(str(exc), code=1)
    if not cases:
        typer.echo("No benchmark cases.")
        return
    table = Table(title="Benchmark cases")
    for heading in ("Name", "Kind", "Origin", "Default", "Description"):
        table.add_column(heading)
    for case in cases:
        table.add_row(
            case.name,
            case.benchmark.kind,
            case.origin,
            "yes" if case.name == default else "",
            case.description or "-",
        )
    console.print(table)


@bench_app.command("show")
def bench_show(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(help="Case name. Omit to show the default case."),
    ] = None,
) -> None:
    """Show one benchmark case."""
    config = _config(ctx)
    try:
        chosen = resolve_case_name(config.home, name)
        if chosen is None:
            _fail("no benchmark case is selected; pass a name or set a default")
            return
        case = show_case(config.home, chosen)
    except CaseError as exc:
        _fail(str(exc), code=1)
    table = Table(title=case.name, show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")
    value = case.benchmark
    rows = (
        ("Kind", value.kind),
        ("Origin", case.origin),
        ("Description", case.description or "-"),
        ("Path", str(case.path)),
        ("Command", " ".join(value.command)),
        ("Model", value.model),
        ("Base URL", value.base_url),
        ("Users", str(value.num_users)),
        ("Rounds", str(value.num_rounds)),
        ("QPS", str(value.qps)),
        ("Time", "-" if value.time is None else str(value.time)),
        ("Source repository", str(value.source_repository or "-")),
    )
    for field, item in rows:
        table.add_row(field, item)
    console.print(table)


@bench_app.command("default")
def bench_default_case(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(help="Case name to select for later runs."),
    ] = None,
    unset: Annotated[
        bool,
        typer.Option("--unset", help="Use config.yaml instead of a case."),
    ] = False,
) -> None:
    """Show or change the default benchmark case."""
    if unset and name is not None:
        _fail("pass either a case name or --unset")
    config = _config(ctx)
    try:
        if unset:
            unset_default_case(config.home)
            typer.echo("Default case cleared. Runs use config.yaml.")
            return
        if name is None:
            current = get_default_name(config.home)
            if current is None:
                typer.echo("No default case. Runs use config.yaml.")
                return
            typer.echo(current)
            return
        case = set_default_case(config.home, name)
    except CaseError as exc:
        _fail(str(exc), code=1)
    typer.echo(f"Default case: {case.name}")


@bench_app.command("import")
def bench_import(
    ctx: typer.Context,
    path: Annotated[
        Path,
        typer.Argument(
            help="YAML file to copy into the user case catalog.",
            exists=True,
            dir_okay=False,
            resolve_path=True,
        ),
    ],
) -> None:
    """Install a benchmark YAML. The filename stem becomes the case name."""
    config = _config(ctx)
    try:
        case = import_case(config.home, path)
    except CaseError as exc:
        _fail(str(exc), code=1)
    typer.echo(f"Imported {case.origin} case {case.name}")
    typer.echo(f"Path: {case.path}")


@bench_app.command("remove")
def bench_remove(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="User case name to delete.")],
) -> None:
    """Delete a user case. Built-in cases cannot be removed."""
    config = _config(ctx)
    try:
        message = remove_case(config.home, name)
    except CaseError as exc:
        _fail(str(exc), code=1)
    typer.echo(message)


@bench_app.command("run")
def bench_run(
    ctx: typer.Context,
    case: Annotated[
        str | None,
        typer.Argument(help="Case name. Omit to use the default case."),
    ] = None,
    exec_env: ExecEnvOption = None,
) -> None:
    """Start one benchmark case in the background."""
    config = _config(ctx)
    _start_managed_benchmark(config, mode="finite", exec_env=exec_env, case=case)


@bench_app.command("stop")
def bench_stop(
    ctx: typer.Context,
    exec_env: ExecEnvOption = None,
) -> None:
    """Stop the managed benchmark on one environment."""
    config = _config(ctx)
    try:
        stop_test(config.home, exec_env=exec_env)
    except (BenchmarkProcessError, ExecEnvError) as exc:
        _fail(str(exc), code=1)
    typer.echo("Benchmark stopped")


@bench_app.command("status")
def bench_status(ctx: typer.Context) -> None:
    """Show managed benchmarks and whether their supervisor is alive."""
    config = _config(ctx)
    try:
        rows = list_tests(config.home)
    except BenchmarkProcessError as exc:
        _fail(str(exc), code=1)
    if not rows:
        typer.echo("No managed benchmarks.")
        return
    table = Table(title="Managed benchmarks")
    for heading in ("Environment", "State", "PID", "Mode", "Started at"):
        table.add_column(heading)
    for row in rows:
        table.add_row(
            row.exec_env,
            row.state,
            str(row.pid) if row.pid is not None else "-",
            row.mode or "-",
            row.started_at or "-",
        )
    console.print(table)


@bench_app.command("logs")
def bench_logs(
    ctx: typer.Context,
    lines: Annotated[
        int, typer.Option("--lines", "-n", min=1, help="Number of recent lines.")
    ] = 100,
    follow: Annotated[
        bool, typer.Option("--follow", "-f", help="Keep printing appended log lines.")
    ] = False,
    exec_env: ExecEnvOption = None,
) -> None:
    """Print the log of one managed benchmark."""
    config = _config(ctx)
    try:
        typer.echo(read_test_log(config.home, exec_env=exec_env, lines=lines), nl=False)
        log_path = test_log_path(config.home, exec_env=exec_env)
    except (BenchmarkProcessError, ExecEnvError) as exc:
        _fail(str(exc), code=1)
    if not follow:
        return
    try:
        with log_path.open(encoding="utf-8", errors="replace") as stream:
            stream.seek(0, 2)
            while True:
                line = stream.readline()
                if line:
                    typer.echo(line, nl=False)
                else:
                    time.sleep(0.25)
    except FileNotFoundError:
        _fail(f"log file does not exist: {log_path}", code=1)
    except KeyboardInterrupt:
        return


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


def _print_exec_env(env) -> None:
    table = Table(title=env.ref, show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")
    table.add_row("Kind", env.kind)
    table.add_row("User", env.user)
    table.add_row("Host", env.host)
    table.add_row("Container", env.container or "-")
    table.add_row("Alias", env.alias or "-")
    table.add_row("SSH port", str(env.ssh_port))
    table.add_row("Enabled", "yes" if env.enabled else "no")
    table.add_row("Note", env.note or "-")
    console.print(table)


@env_app.command("list")
def env_list(ctx: typer.Context) -> None:
    """List local plus every registered execution environment."""
    config = _config(ctx)
    try:
        envs = list_exec_envs(config.home)
    except ExecEnvError as exc:
        _fail(str(exc), code=1)
    table = Table(title="Execution environments")
    for heading in ("Ref", "Kind", "Alias", "SSH port", "Enabled", "Note"):
        table.add_column(heading)
    for env in envs:
        table.add_row(
            env.ref,
            env.kind,
            env.alias or "-",
            "-" if env.kind == "local" else str(env.ssh_port),
            "yes" if env.enabled else "no",
            env.note or "-",
        )
    console.print(table)


@env_app.command("add")
def env_add(
    ctx: typer.Context,
    spec: Annotated[
        str,
        typer.Argument(help="user@host or user@host:container."),
    ],
    alias: Annotated[
        str | None,
        typer.Option("--alias", help="Short name used in place of the ref."),
    ] = None,
    ssh_port: Annotated[
        int,
        typer.Option("--ssh-port", min=1, max=65535, help="SSH port on the host."),
    ] = 22,
    note: Annotated[
        str,
        typer.Option("--note", help="Short note stored with the environment."),
    ] = "",
) -> None:
    """Register a physical machine or a container on that machine."""
    config = _config(ctx)
    try:
        env = add_exec_env(
            config.home, spec, alias=alias, ssh_port=ssh_port, note=note
        )
    except ExecEnvError as exc:
        _fail(str(exc), code=1)
    typer.echo(f"Added {env.kind} {env.ref}")
    if env.alias:
        typer.echo(f"Alias: {env.alias}")


@env_app.command("remove")
def env_remove(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument(help="Environment ref or alias.")],
) -> None:
    """Unregister an environment. The local environment cannot be removed."""
    config = _config(ctx)
    try:
        env = remove_exec_env(config.home, ref)
    except ExecEnvError as exc:
        _fail(str(exc), code=1)
    typer.echo(f"Removed {env.ref}")


@env_app.command("show")
def env_show(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument(help="Environment ref or alias.")],
) -> None:
    """Show one execution environment."""
    config = _config(ctx)
    try:
        env = show_exec_env(config.home, ref)
    except ExecEnvError as exc:
        _fail(str(exc), code=1)
    _print_exec_env(env)


@env_app.command("probe")
def env_probe(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument(help="Environment ref or alias.")],
) -> None:
    """Check that an environment can run a command."""
    config = _config(ctx)
    try:
        result = probe_exec_env(config.home, ref)
    except ExecEnvError as exc:
        _fail(str(exc), code=1)
    if not result.ok:
        _fail(f"{result.ref}: {result.detail}", code=1)
    typer.echo(f"{result.ref}: {result.detail}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
