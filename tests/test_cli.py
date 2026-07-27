from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import lmcat.cli as cli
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
    assert "init" in result.stdout


def test_each_command_group_has_detailed_help():
    for arguments in (
        ["vllm", "--help"],
        ["vllm", "start", "--help"],
        ["bench", "run", "--help"],
        ["res", "--help"],
    ):
        result = runner.invoke(app, arguments)
        assert result.exit_code == 0, result.stdout
        assert "Usage:" in result.stdout
        assert "Options" in result.stdout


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
