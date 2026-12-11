from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lmcat.cli import app
from lmcat.config import initialize_home
from lmcat.demo import (
    hbm_database,
    install_demo_databases,
    package_dir,
    results_database,
)
from lmcat.results import ResultRepository, RunStart
from lmcat.site.app import serve_site_app

runner = CliRunner()


def _run() -> RunStart:
    return RunStart(
        benchmark="multi-round-qa",
        model="Qwen3-32B",
        base_url="http://127.0.0.1:8055/v1",
        parameters={},
        config_path="test",
    )


def test_packaged_demo_databases_hold_real_rows(tmp_path: Path):
    results = package_dir() / "results-demo.db"
    hbm = package_dir() / "hbm-demo.db"

    assert results.stat().st_size > 1000
    assert 50_000 < hbm.stat().st_size < 3_000_000
    copied = tmp_path / "results-demo.db"
    shutil.copyfile(results, copied)
    repository = ResultRepository(copied)
    rows = repository.list_runs(full=False, limit=100)
    assert len(rows) == 32
    assert {row["benchmark"] for row in rows} == {
        "prefix-repetition",
        "prefix-repetition-cap",
    }
    with sqlite3.connect(hbm) as connection:
        count = connection.execute("SELECT COUNT(*) FROM samples").fetchone()
        span = connection.execute("SELECT MIN(ts), MAX(ts) FROM samples").fetchone()
        machines = connection.execute(
            "SELECT DISTINCT machine FROM samples ORDER BY machine"
        ).fetchall()
    assert count is not None and int(count[0]) > 1000
    assert span is not None and int(span[1]) - int(span[0]) <= 86400
    assert [row[0] for row in machines] == ["hwb12", "hwb137", "hwb25", "hwb8"]


def test_install_does_not_replace_an_existing_demo_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "results-demo.db").write_bytes(b"results")
    (package / "hbm-demo.db").write_bytes(b"hbm")
    monkeypatch.setattr("lmcat.demo.package_dir", lambda: package)
    home = tmp_path / "home"

    install_demo_databases(home)
    (package / "results-demo.db").write_bytes(b"newer-results")
    install_demo_databases(home)

    assert (home / "results-demo.db").read_bytes() == b"results"
    assert (home / "hbmm" / "hbm-demo.db").read_bytes() == b"hbm"


def test_demo_switches_select_databases_independently(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "results-demo.db").write_bytes(b"results")
    (package / "hbm-demo.db").write_bytes(b"hbm")
    monkeypatch.setattr("lmcat.demo.package_dir", lambda: package)

    assert results_database(tmp_path) == tmp_path / "lmcat.db"
    assert hbm_database(tmp_path) == tmp_path / "hbmm" / "hbm.db"

    results_on = runner.invoke(app, ["demo", "results", "on"])
    assert results_on.exit_code == 0, results_on.stderr
    assert "demo snapshot" in results_on.stdout
    assert results_database(tmp_path) == tmp_path / "results-demo.db"
    assert hbm_database(tmp_path) == tmp_path / "hbmm" / "hbm.db"
    assert (tmp_path / "results-demo.db").read_bytes() == b"results"

    hbm_on = runner.invoke(app, ["demo", "hbm", "on"])
    assert hbm_on.exit_code == 0, hbm_on.stderr
    assert "does not write" in hbm_on.stdout
    assert hbm_database(tmp_path) == tmp_path / "hbmm" / "hbm-demo.db"
    assert results_database(tmp_path) == tmp_path / "results-demo.db"

    results_off = runner.invoke(app, ["demo", "results", "off"])
    hbm_off = runner.invoke(app, ["demo", "hbm", "off"])
    assert results_off.exit_code == 0
    assert hbm_off.exit_code == 0
    assert results_database(tmp_path) == tmp_path / "lmcat.db"
    assert hbm_database(tmp_path) == tmp_path / "hbmm" / "hbm.db"
    assert (tmp_path / "hbmm" / "hbm-demo.db").is_file()


def test_demo_switch_rejects_unknown_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))

    result = runner.invoke(app, ["demo", "results", "maybe"])

    assert result.exit_code != 0
    assert results_database(tmp_path) == tmp_path / "lmcat.db"


def test_res_reads_the_selected_results_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))
    initialize_home(tmp_path)
    live = ResultRepository(tmp_path / "lmcat.db")
    live_run = _run()
    live.start_run(
        RunStart(
            benchmark=live_run.benchmark,
            model="live-model",
            base_url=live_run.base_url,
            parameters={},
            config_path="live",
        ),
        csv_path="live.csv",
        log_path="live.log",
    )
    package = tmp_path / "pkg"
    package.mkdir()
    demo = ResultRepository(package / "results-demo.db")
    demo.start_run(
        RunStart(
            benchmark="prefix-repetition",
            model="demo-model",
            base_url=live_run.base_url,
            parameters={},
            config_path="demo",
        ),
        csv_path="demo.csv",
        log_path="demo.log",
    )
    (package / "hbm-demo.db").write_bytes(b"hbm")
    monkeypatch.setattr("lmcat.demo.package_dir", lambda: package)

    turned_on = runner.invoke(app, ["demo", "results", "on"])
    assert turned_on.exit_code == 0, turned_on.stderr
    listed = runner.invoke(app, ["res"])
    assert listed.exit_code == 0, listed.stderr
    assert "demo-model" in listed.stdout
    assert "live-model" not in listed.stdout

    turned_off = runner.invoke(app, ["demo", "results", "off"])
    assert turned_off.exit_code == 0
    listed_live = runner.invoke(app, ["res"])
    assert listed_live.exit_code == 0, listed_live.stderr
    assert "live-model" in listed_live.stdout
    assert "demo-model" not in listed_live.stdout


def test_site_uses_demo_databases_when_switches_are_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    captured: dict[str, object] = {}

    def fake_create_app(**kwargs):
        captured.update(kwargs)

        class _App:
            pass

        return _App()

    monkeypatch.setattr("lmcat.site.app.create_app", fake_create_app)
    (tmp_path / "demo.json").write_text(
        '{"results": true, "hbm": true}\n', encoding="utf-8"
    )

    assert serve_site_app(tmp_path) is not None
    assert captured["results_db"] == tmp_path / "results-demo.db"
    assert captured["hbm_db"] == tmp_path / "hbmm" / "hbm-demo.db"
    assert captured["record_hbm"] is False
    assert captured["demo"] is False
