from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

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
