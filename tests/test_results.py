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
    assert row["status"] == "succeeded"
    assert row["benchmark"] == "multi-round-qa"
    assert row["parameters"] == {"num_users": 100, "qps": 0.5}
    assert row["total_requests"] == 20
    assert row["average_ttft"] == pytest.approx(0.12)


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
        "started_at",
        "status",
        "benchmark",
        "model",
        "source_commit",
        "total_requests",
        "actual_qps",
        "average_ttft",
    }


def test_export_xlsx_contains_headers_and_data(
    repository: ResultRepository, sample_run: RunStart, tmp_path: Path
):
    repository.start_run(sample_run, csv_path="/tmp/a.csv", log_path="/tmp/a.log")

    output = repository.export_xlsx(tmp_path / "results.xlsx")

    sheet = load_workbook(output).active
    assert sheet["A1"].value == "id"
    assert sheet["A2"].value == 1
    assert sheet.max_row == 2
