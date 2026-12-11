from __future__ import annotations

import csv
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import lmcat.cli as cli
import lmcat.runs as runs
from lmcat.cli import app
from lmcat.config import initialize_home
from lmcat.results import ResultRepository, RunStart

runner = CliRunner()


def test_root_help_lists_command_groups():
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "vllm" in result.stdout
    assert "bench" in result.stdout
    assert "res" in result.stdout
    assert "env" in result.stdout
    assert "init" in result.stdout
    assert "serve" in result.stdout
    assert "web" in result.stdout
    assert "hbmm" in result.stdout
    assert "demo" in result.stdout


def test_each_command_group_has_detailed_help():
    for arguments in (
        ["vllm", "--help"],
        ["vllm", "start", "--help"],
        ["bench", "list", "--help"],
        ["bench", "run", "--help"],
        ["bench", "default", "--help"],
        ["bench", "stop", "--help"],
        ["bench", "status", "--help"],
        ["env", "--help"],
        ["env", "add", "--help"],
        ["res", "--help"],
        ["web", "--help"],
        ["web", "start", "--help"],
        ["hbmm", "--help"],
        ["hbmm", "start", "--help"],
        ["hbmm", "stop", "--help"],
        ["demo", "--help"],
        ["demo", "results", "--help"],
        ["demo", "hbm", "--help"],
    ):
        result = runner.invoke(app, arguments)
        assert result.exit_code == 0, result.stdout
        assert "Usage:" in result.stdout
        assert "Options" in result.stdout


def test_hbmm_start_and_stop_toggle_collection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from lmcat.hbmm import collection_enabled

    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))

    assert collection_enabled(tmp_path) is True
    stop = runner.invoke(app, ["hbmm", "stop"])
    assert stop.exit_code == 0
    assert "is off" in stop.stdout
    assert collection_enabled(tmp_path) is False

    start = runner.invoke(app, ["hbmm", "start"])
    assert start.exit_code == 0
    assert "is on" in start.stdout
    assert collection_enabled(tmp_path) is True


def test_init_creates_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))

    result = runner.invoke(app, ["init"])

    assert result.exit_code == 0
    assert (tmp_path / "config.yaml").exists()
    assert str(tmp_path / "config.yaml") in result.stdout


def test_configuration_error_is_concise(tmp_path: Path):
    result = runner.invoke(
        app, ["-c", str(tmp_path / "missing.yaml"), "vllm", "status"]
    )

    assert result.exit_code != 0
    assert "configuration does not exist" in result.stderr
    assert "Traceback" not in result.stderr


def test_res_lists_database_rows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    repository = ResultRepository(tmp_path / "lmcat.db")
    repository.start_run(
        RunStart(
            benchmark="multi-round-qa",
            model="Qwen3-32B",
            base_url="http://127.0.0.1:8055/v1",
            parameters={},
            config_path=str(tmp_path / "config.yaml"),
        ),
        csv_path="/tmp/result.csv",
        log_path="/tmp/result.log",
    )

    result = runner.invoke(app, ["res"])

    assert result.exit_code == 0
    assert "multi-round-qa" in result.stdout
    assert "Qwen3-32B" in result.stdout
    assert "actual_qps (req/s)" in result.stdout
    assert "average_ttft (s)" in result.stdout


def test_res_csv_exports_all_records(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    repository = ResultRepository(tmp_path / "lmcat.db")
    repository.start_run(
        RunStart(
            benchmark="multi-round-qa",
            model="Qwen3-32B",
            base_url="http://127.0.0.1:8055/v1",
            parameters={"qps": 0.5},
            config_path=str(tmp_path / "config.yaml"),
        ),
        csv_path="/tmp/result.csv",
        log_path="/tmp/result.log",
    )
    output = tmp_path / "results.csv"

    result = runner.invoke(app, ["res", "csv", "-o", str(output)])

    assert result.exit_code == 0, result.stdout
    assert output.exists()
    with output.open(newline="", encoding="utf-8") as csv_file:
        rows = list(csv.DictReader(csv_file))
    assert rows[0]["benchmark"] == "multi-round-qa"
    assert rows[0]["parameters"] == '{"qps": 0.5}'


def test_logs_prints_requested_tail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    log_path = tmp_path / "logs" / "vllm.log"
    log_path.write_text("one\ntwo\nthree\n", encoding="utf-8")

    result = runner.invoke(app, ["vllm", "logs", "-n", "2"])

    assert result.exit_code == 0
    assert result.stdout == "two\nthree\n"


@pytest.fixture
def fake_vllm_manager(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[str, bool | None]] = []

    class FakeManager:
        def __init__(self, home: Path):
            self.log_path = home / "logs" / "vllm.log"

        def start(self, _config, *, wait: bool):
            calls.append(("start", wait))
            return SimpleNamespace(pid=12345)

        def stop(self, *, timeout: float, force: bool = False):
            calls.append(("stop", force))

    monkeypatch.setattr(cli, "VLLMProcessManager", FakeManager)
    return calls


def test_vllm_start_returns_after_launch_and_prints_follow_up_commands(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_vllm_manager,
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    result = runner.invoke(app, ["vllm", "start"])

    assert result.exit_code == 0
    assert fake_vllm_manager == [("start", False)]
    assert "launch triggered" in result.stdout
    assert "PID: 12345" in result.stdout
    assert "lmcat vllm status" in result.stdout
    assert "lmcat vllm logs -f" in result.stdout
    assert "Ready:" not in result.stdout


def test_vllm_start_waits_only_when_requested(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_vllm_manager,
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    result = runner.invoke(app, ["vllm", "start", "--wait"])

    assert result.exit_code == 0
    assert fake_vllm_manager == [("start", True)]
    assert "Ready: http://127.0.0.1:8055/v1/models" in result.stdout


@pytest.mark.parametrize(
    ("arguments", "expected_wait"),
    [(["vllm", "restart"], False), (["vllm", "restart", "--wait"], True)],
)
def test_vllm_restart_uses_the_same_wait_contract(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fake_vllm_manager,
    arguments: list[str],
    expected_wait: bool,
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    result = runner.invoke(app, arguments)

    assert result.exit_code == 0
    assert fake_vllm_manager == [("stop", False), ("start", expected_wait)]
    assert "lmcat vllm status" in result.stdout
    assert "lmcat vllm logs -f" in result.stdout


def test_vllm_start_help_exposes_wait_instead_of_no_wait():
    result = runner.invoke(app, ["vllm", "start", "--help"])

    assert result.exit_code == 0
    assert "--wait" in result.stdout
    assert "--no-wait" not in result.stdout


def test_bench_starts_one_managed_background_task(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    calls = []

    class FakeBenchManager:
        def __init__(self, _home):
            pass

        def start(self, command, *, mode, exec_env=None):
            calls.append((command, mode, exec_env))
            return SimpleNamespace(pid=2468, exec_env=exec_env)

    monkeypatch.setattr(runs, "BenchmarkProcessManager", FakeBenchManager)
    monkeypatch.setattr(
        runs, "benchmark_worker_command", lambda *_args, **_kwargs: ["worker"]
    )

    result = runner.invoke(app, ["bench"])

    assert result.exit_code == 0
    assert calls == [(["worker"], "finite", None)]
    assert "PID: 2468" in result.stdout
    assert "Environment: local" in result.stdout
    assert "lmcat bench stop" in result.stdout


def test_bench_stop_is_exposed_and_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    calls = []

    class FakeBenchManager:
        def __init__(self, _home):
            pass

        def stop(self, *, timeout=5, exec_env=None):
            calls.append(("stop", exec_env))

    monkeypatch.setattr(runs, "BenchmarkProcessManager", FakeBenchManager)

    result = runner.invoke(app, ["bench", "stop"])

    assert result.exit_code == 0
    assert calls == [("stop", None)]
    assert "stopped" in result.stdout


def test_serve_once_triggers_one_managed_cycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    calls = []

    class FakeManager:
        log_path = tmp_path / "logs" / "serve.log"

        def __init__(self, _home):
            pass

        def start(self, command, *, schedule, mode):
            calls.append((command, schedule, mode))
            return SimpleNamespace(pid=9876)

    monkeypatch.setattr(cli, "ServeProcessManager", FakeManager)
    monkeypatch.setattr(
        cli, "serve_worker_command", lambda *_args, **_kwargs: ["serve-worker"]
    )

    result = runner.invoke(app, ["serve", "once"])

    assert result.exit_code == 0
    assert calls == [(["serve-worker"], "02:00", "once")]
    assert "PID: 9876" in result.stdout
    assert "lmcat serve status" in result.stdout


def test_serve_now_triggers_immediate_cycle_then_scheduler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    calls = []

    class FakeManager:
        log_path = tmp_path / "logs" / "serve.log"

        def __init__(self, _home):
            pass

        def start(self, command, *, schedule, mode):
            calls.append((command, schedule, mode))
            return SimpleNamespace(pid=8765)

    monkeypatch.setattr(cli, "ServeProcessManager", FakeManager)
    monkeypatch.setattr(
        cli, "serve_worker_command", lambda *_args, **_kwargs: ["serve-worker", "--now"]
    )

    result = runner.invoke(app, ["serve", "now"])

    assert result.exit_code == 0
    assert calls == [(["serve-worker", "--now"], "02:00", "now")]
    assert "PID: 8765" in result.stdout
    assert "Web:" not in result.stdout


def test_serve_start_triggers_scheduler_and_returns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    calls = []

    class FakeManager:
        log_path = tmp_path / "logs" / "serve.log"

        def __init__(self, _home):
            pass

        def start(self, command, *, schedule, mode):
            calls.append((command, schedule, mode))
            return SimpleNamespace(pid=6789)

    monkeypatch.setattr(cli, "ServeProcessManager", FakeManager)
    monkeypatch.setattr(
        cli, "serve_worker_command", lambda *_args, **_kwargs: ["serve-worker"]
    )

    result = runner.invoke(app, ["serve", "start"])

    assert result.exit_code == 0
    assert calls == [(["serve-worker"], "02:00", "scheduler")]
    assert "launch triggered successfully" in result.stdout
    assert "PID: 6789" in result.stdout


def test_serve_status_reports_process_and_cycle_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    class FakeManager:
        def __init__(self, _home):
            pass

        def status(self):
            return SimpleNamespace(
                state="running",
                pid=4321,
                started_at="2026-07-28T00:00:00+00:00",
                schedule="02:00",
                mode="scheduler",
                cycle_active=True,
            )

    monkeypatch.setattr(cli, "ServeProcessManager", FakeManager)

    result = runner.invoke(app, ["serve", "status"])

    assert result.exit_code == 0
    assert "running" in result.stdout
    assert "4321" in result.stdout
    assert "active" in result.stdout


def test_root_status_reports_scheduler_without_the_site(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    class FakeManager:
        def __init__(self, _home):
            pass

        def status(self):
            return SimpleNamespace(
                state="running",
                pid=4321,
                started_at="2026-07-28T00:00:00+00:00",
                schedule="02:00",
                mode="scheduler",
                cycle_active=False,
            )

    monkeypatch.setattr(cli, "ServeProcessManager", FakeManager)

    result = runner.invoke(app, ["status"])

    assert result.exit_code == 0, result.stdout
    assert "running" in result.stdout
    assert "Web health" not in result.stdout


def test_web_start_triggers_the_site_and_returns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    calls = []

    class FakeManager:
        log_path = tmp_path / "logs" / "web.log"

        def __init__(self, _home):
            pass

        def start(self, command):
            calls.append(command)
            return SimpleNamespace(pid=2468)

    monkeypatch.setattr(cli, "WebProcessManager", FakeManager)
    monkeypatch.setattr(
        cli, "web_worker_command", lambda *_args, **_kwargs: ["web-worker"]
    )

    result = runner.invoke(app, ["web", "start"])

    assert result.exit_code == 0
    assert calls == [["web-worker"]]
    assert "PID: 2468" in result.stdout
    assert "Web: http://0.0.0.0:8999" in result.stdout


def test_web_status_reports_site_health(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    class FakeManager:
        def __init__(self, _home):
            pass

        def status(self):
            return SimpleNamespace(
                state="running",
                pid=1357,
                started_at="2026-07-28T00:00:00+00:00",
            )

    monkeypatch.setattr(cli, "WebProcessManager", FakeManager)
    monkeypatch.setattr(cli, "web_is_healthy", lambda *_args, **_kwargs: True)

    result = runner.invoke(app, ["web", "status"])

    assert result.exit_code == 0, result.stdout
    assert "Web health" in result.stdout
    assert "healthy" in result.stdout
    assert "1357" in result.stdout


def test_serve_stop_only_reports_shutdown_trigger(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    class FakeManager:
        def __init__(self, _home):
            pass

        def stop(self):
            return SimpleNamespace(state="stopping", cycle_active=True)

    monkeypatch.setattr(cli, "ServeProcessManager", FakeManager)

    result = runner.invoke(app, ["serve", "stop"])

    assert result.exit_code == 0
    assert "stop triggered successfully" in result.stdout
    assert "current daily cycle will finish" in result.stdout


def test_vllm_busy_triggers_vllm_and_unlimited_benchmark(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    calls = []

    class FakeVLLM:
        def __init__(self, _home):
            pass

        def status(self, _config):
            return SimpleNamespace(endpoint_ready=False, process_alive=False)

        def start(self, _config, *, wait):
            calls.append(("vllm", wait))

    class FakeBench:
        def __init__(self, _home):
            pass

        def start(self, command, *, mode, exec_env=None):
            calls.append(("bench", command, mode, exec_env))
            return SimpleNamespace(pid=1357, exec_env=exec_env)

    monkeypatch.setattr(cli, "VLLMProcessManager", FakeVLLM)
    monkeypatch.setattr(runs, "BenchmarkProcessManager", FakeBench)
    monkeypatch.setattr(
        runs, "benchmark_worker_command", lambda *_args, **_kwargs: ["busy-worker"]
    )

    result = runner.invoke(app, ["vllm", "busy"])

    assert result.exit_code == 0
    assert calls == [
        ("vllm", False),
        ("bench", ["busy-worker"], "busy", None),
    ]


def test_env_add_list_show_and_remove(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    added = runner.invoke(
        app,
        ["env", "add", "root@10.0.0.8:box", "--alias", "hwb8", "--note", "npu"],
    )
    listed = runner.invoke(app, ["env", "list"])
    shown = runner.invoke(app, ["env", "show", "hwb8"])
    removed = runner.invoke(app, ["env", "remove", "hwb8"])
    gone = runner.invoke(app, ["env", "show", "hwb8"])

    assert added.exit_code == 0, added.stderr
    assert "Added container root@10.0.0.8:box" in added.stdout
    assert listed.exit_code == 0
    assert "local" in listed.stdout
    assert "hwb8" in listed.stdout
    assert shown.exit_code == 0
    assert "box" in shown.stdout
    assert removed.exit_code == 0
    assert gone.exit_code != 0
    assert "unknown execution environment" in gone.stderr


def test_bench_run_uses_a_registered_exec_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    added = runner.invoke(app, ["env", "add", "root@10.0.0.8", "--alias", "hwb8"])
    assert added.exit_code == 0, added.stderr
    calls = []

    class FakeBenchManager:
        def __init__(self, _home):
            pass

        def start(self, command, *, mode, exec_env=None):
            calls.append((command, mode, exec_env))
            return SimpleNamespace(pid=42, exec_env=exec_env)

    monkeypatch.setattr(runs, "BenchmarkProcessManager", FakeBenchManager)
    monkeypatch.setattr(
        runs,
        "benchmark_worker_command",
        lambda *_args, **kwargs: ["worker", kwargs.get("exec_env")],
    )

    result = runner.invoke(app, ["bench", "run", "--exec-env", "hwb8"])

    assert result.exit_code == 0, result.stderr
    assert calls == [(["worker", "root@10.0.0.8"], "finite", "root@10.0.0.8")]
    assert "Environment: root@10.0.0.8" in result.stdout
    assert "lmcat bench stop --exec-env root@10.0.0.8" in result.stdout


def test_bench_rejects_an_unknown_exec_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)

    result = runner.invoke(app, ["bench", "--exec-env", "root@10.9.9.9"])

    assert result.exit_code != 0
    assert "unknown execution environment" in result.stderr
    assert "Traceback" not in result.stderr


def test_bench_lists_and_selects_cases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    listed = runner.invoke(app, ["bench", "list"])
    shown = runner.invoke(app, ["bench", "show"])
    selected = runner.invoke(app, ["bench", "default"])

    assert listed.exit_code == 0, listed.stderr
    assert "multi-round-qa" in listed.stdout
    assert "yes" in listed.stdout
    assert shown.exit_code == 0, shown.stderr
    assert "Qwen3-32B" in shown.stdout
    assert selected.stdout.strip() == "multi-round-qa"


def test_bench_run_passes_the_named_case(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    source = tmp_path / "short-qa.yaml"
    source.write_text(
        (tmp_path / "cases" / "multi-round-qa.yaml")
        .read_text(encoding="utf-8")
        .replace("name: multi-round-qa", "name: short-qa")
        .replace("num_users: 100", "num_users: 4"),
        encoding="utf-8",
    )
    imported = runner.invoke(app, ["bench", "import", str(source)])
    assert imported.exit_code == 0, imported.stderr
    seen: dict[str, object] = {}

    class FakeBenchManager:
        def __init__(self, _home):
            pass

        def start(self, command, *, mode, exec_env=None):
            return SimpleNamespace(pid=9, exec_env=exec_env)

    def command(*_args, **kwargs):
        seen.update(kwargs)
        return ["worker"]

    monkeypatch.setattr(runs, "BenchmarkProcessManager", FakeBenchManager)
    monkeypatch.setattr(runs, "benchmark_worker_command", command)

    result = runner.invoke(app, ["bench", "run", "short-qa"])

    assert result.exit_code == 0, result.stderr
    assert seen["case"] == "short-qa"
    assert "Case: short-qa" in result.stdout
