import sqlite3
import uuid
from pathlib import Path

import pytest
from openpyxl import load_workbook

from lmcat.results import BenchmarkMetrics, ResultRepository, RunStart


@pytest.fixture
def repository(tmp_path: Path) -> ResultRepository:
    return ResultRepository(tmp_path / "lmcat.db")


@pytest.fixture
def sample_run() -> RunStart:
    return RunStart(
        benchmark="multi-round-qa",
        model="Qwen3-32B",
        base_url="http://127.0.0.1:8055/v1",
        parameters={"num_users": 100, "qps": 0.5},
        config_path="/home/test/.lmcat/config.yaml",
        source_commit="abc123",
        lmcache_version="0.4.4",
        vllm_command=["vllm", "serve", "model"],
        vllm_env={"HCCL_BUFFSIZE": "1024"},
        benchmark_command=["python3", "multi-round-qa.py", "--qps", "0.5"],
    )


@pytest.fixture
def sample_metrics() -> BenchmarkMetrics:
    return BenchmarkMetrics(
        total_requests=20,
        actual_qps=0.49,
        input_tokens_per_second=1000.0,
        output_tokens_per_second=500.0,
        average_generation_throughput=25.0,
        average_ttft=0.12,
        average_tpot_ms=105.5,
    )


def test_insert_and_list_round_trip(
    repository: ResultRepository,
    sample_run: RunStart,
    sample_metrics: BenchmarkMetrics,
):
    run_id = repository.start_run(
        sample_run, csv_path="/tmp/run.csv", log_path="/tmp/run.log"
    )

    repository.finish_run(run_id, sample_metrics)

    row = repository.list_runs(full=True)[0]
    assert row["id"] == run_id
    assert uuid.UUID(row["uuid"]).version == 4
    assert row["status"] == "succeeded"
    assert row["benchmark"] == "multi-round-qa"
    assert row["parameters"] == {"num_users": 100, "qps": 0.5}
    assert row["total_requests"] == 20
    assert row["average_ttft"] == pytest.approx(0.12)
    assert row["average_tpot_ms"] == pytest.approx(105.5)
    assert row["lmcache_version"] == "0.4.4"
    assert row["vllm_command"] == ["vllm", "serve", "model"]
    assert row["vllm_env"] == {"HCCL_BUFFSIZE": "1024"}
    assert row["benchmark_command"][-2:] == ["--qps", "0.5"]


def test_failure_preserves_error_and_artifact_paths(
    repository: ResultRepository, sample_run: RunStart
):
    run_id = repository.start_run(
        sample_run, csv_path="/tmp/run.csv", log_path="/tmp/run.log"
    )

    repository.fail_run(run_id, "benchmark exited with code 2")

    row = repository.list_runs(full=True)[0]
    assert row["status"] == "failed"
    assert row["error"] == "benchmark exited with code 2"
    assert row["log_path"] == "/tmp/run.log"


def test_summary_listing_returns_selected_columns(
    repository: ResultRepository, sample_run: RunStart
):
    repository.start_run(sample_run, csv_path="/tmp/a.csv", log_path="/tmp/a.log")

    row = repository.list_runs(full=False)[0]

    assert set(row) == {
        "id",
        "uuid",
        "started_at",
        "status",
        "benchmark",
        "model",
        "source_commit",
        "total_requests",
        "actual_qps",
        "average_ttft",
    }


def test_summary_listing_filters_by_model(
    repository: ResultRepository, sample_run: RunStart
):
    repository.start_run(sample_run, csv_path="/tmp/a.csv", log_path="/tmp/a.log")

    assert repository.list_runs(full=False, model="other-model") == []
    rows = repository.list_runs(full=False, model="Qwen3-32B")
    assert rows[0]["model"] == "Qwen3-32B"


def test_summary_listing_filters_by_commit_prefix(
    repository: ResultRepository, sample_run: RunStart
):
    repository.start_run(sample_run, csv_path="/tmp/a.csv", log_path="/tmp/a.log")

    rows = repository.list_runs(full=False, source_commit="abc")

    assert rows[0]["source_commit"] == "abc123"


def test_export_xlsx_contains_headers_and_data(
    repository: ResultRepository, sample_run: RunStart, tmp_path: Path
):
    repository.start_run(sample_run, csv_path="/tmp/a.csv", log_path="/tmp/a.log")

    output = repository.export_xlsx(tmp_path / "results.xlsx")

    sheet = load_workbook(output).active
    assert sheet["A1"].value == "id"
    assert sheet["A2"].value == 1
    assert sheet.max_row == 2


def test_latest_source_commit_returns_newest_attempt(
    repository: ResultRepository, sample_run: RunStart
):
    repository.start_run(sample_run, csv_path="/tmp/a.csv", log_path="/tmp/a.log")
    repository.start_run(
        RunStart(
            **{
                **sample_run.__dict__,
                "source_commit": "def456",
            }
        ),
        csv_path="/tmp/b.csv",
        log_path="/tmp/b.log",
    )

    assert repository.latest_source_commit() == "def456"


def test_legacy_database_receives_a_stable_uuid(tmp_path: Path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE schema_meta (version INTEGER NOT NULL);
            INSERT INTO schema_meta(version) VALUES (2);
            CREATE TABLE benchmark_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                benchmark TEXT NOT NULL,
                model TEXT NOT NULL,
                base_url TEXT NOT NULL,
                source_commit TEXT,
                lmcache_version TEXT,
                config_path TEXT NOT NULL,
                parameters_json TEXT NOT NULL,
                vllm_command_json TEXT NOT NULL,
                vllm_env_json TEXT NOT NULL,
                benchmark_command_json TEXT NOT NULL,
                csv_path TEXT NOT NULL,
                log_path TEXT NOT NULL,
                error TEXT,
                total_requests INTEGER,
                actual_qps REAL,
                input_tokens_per_second REAL,
                output_tokens_per_second REAL,
                average_generation_throughput REAL,
                average_ttft REAL,
                average_tpot_ms REAL
            );
            INSERT INTO benchmark_runs (
                started_at, status, benchmark, model, base_url, config_path,
                parameters_json, vllm_command_json, vllm_env_json,
                benchmark_command_json, csv_path, log_path
            ) VALUES (
                '2026-01-01T00:00:00+00:00', 'succeeded', 'multi-round-qa',
                'Qwen3-32B', 'http://127.0.0.1:8055/v1', 'demo',
                '{}', '[]', '{}', '[]', 'a.csv', 'a.log'
            );
            """
        )

    first = ResultRepository(path).list_runs(full=False)[0]["uuid"]
    second = ResultRepository(path).list_runs(full=False)[0]["uuid"]

    assert uuid.UUID(first).version == 4
    assert second == first
