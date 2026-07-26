"""SQLite-backed benchmark result storage."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook

SCHEMA_VERSION = 1

FULL_COLUMNS = (
    "id",
    "started_at",
    "finished_at",
    "status",
    "benchmark",
    "model",
    "base_url",
    "source_commit",
    "config_path",
    "parameters_json",
    "csv_path",
    "log_path",
    "error",
    "total_requests",
    "actual_qps",
    "input_tokens_per_second",
    "output_tokens_per_second",
    "average_generation_throughput",
    "average_ttft",
)

SUMMARY_COLUMNS = (
    "id",
    "started_at",
    "status",
    "benchmark",
    "model",
    "source_commit",
    "total_requests",
    "actual_qps",
    "average_ttft",
)


@dataclass(frozen=True)
class RunStart:
    benchmark: str
    model: str
    base_url: str
    parameters: dict[str, Any]
    config_path: str
    source_commit: str | None = None


@dataclass(frozen=True)
class BenchmarkMetrics:
    total_requests: int
    actual_qps: float
    input_tokens_per_second: float
    output_tokens_per_second: float
    average_generation_throughput: float
    average_ttft: float


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ResultRepository:
    """Persist benchmark runs without exposing SQLite to the rest of lmcat."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_meta (
                    version INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS benchmark_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    benchmark TEXT NOT NULL,
                    model TEXT NOT NULL,
                    base_url TEXT NOT NULL,
                    source_commit TEXT,
                    config_path TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    csv_path TEXT NOT NULL,
                    log_path TEXT NOT NULL,
                    error TEXT,
                    total_requests INTEGER,
                    actual_qps REAL,
                    input_tokens_per_second REAL,
                    output_tokens_per_second REAL,
                    average_generation_throughput REAL,
                    average_ttft REAL
                );
                """
            )
            row = connection.execute(
                "SELECT version FROM schema_meta LIMIT 1"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO schema_meta(version) VALUES (?)", (SCHEMA_VERSION,)
                )
            elif row["version"] != SCHEMA_VERSION:
                raise RuntimeError(
                    f"unsupported database schema version: {row['version']}"
                )

    def start_run(self, run: RunStart, *, csv_path: str, log_path: str) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO benchmark_runs (
                    started_at, status, benchmark, model, base_url,
                    source_commit, config_path, parameters_json, csv_path, log_path
                ) VALUES (?, 'running', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _now(),
                    run.benchmark,
                    run.model,
                    run.base_url,
                    run.source_commit,
                    run.config_path,
                    json.dumps(run.parameters, ensure_ascii=False, sort_keys=True),
                    csv_path,
                    log_path,
                ),
            )
            return int(cursor.lastrowid)

    def finish_run(self, run_id: int, metrics: BenchmarkMetrics) -> None:
        values = asdict(metrics)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE benchmark_runs SET
                    finished_at = ?,
                    status = 'succeeded',
                    total_requests = ?,
                    actual_qps = ?,
                    input_tokens_per_second = ?,
                    output_tokens_per_second = ?,
                    average_generation_throughput = ?,
                    average_ttft = ?
                WHERE id = ?
                """,
                (
                    _now(),
                    values["total_requests"],
                    values["actual_qps"],
                    values["input_tokens_per_second"],
                    values["output_tokens_per_second"],
                    values["average_generation_throughput"],
                    values["average_ttft"],
                    run_id,
                ),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"unknown benchmark run: {run_id}")

    def fail_run(self, run_id: int, error: str) -> None:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE benchmark_runs
                SET finished_at = ?, status = 'failed', error = ?
                WHERE id = ?
                """,
                (_now(), error, run_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"unknown benchmark run: {run_id}")

    def list_runs(self, *, full: bool, limit: int = 50) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        columns = FULL_COLUMNS if full else SUMMARY_COLUMNS
        query = (
            f"SELECT {', '.join(columns)} FROM benchmark_runs ORDER BY id DESC LIMIT ?"
        )
        with self._connect() as connection:
            rows = connection.execute(query, (limit,)).fetchall()
        result = [dict(row) for row in rows]
        if full:
            for row in result:
                row["parameters"] = json.loads(row.pop("parameters_json"))
        return result

    def export_xlsx(self, output: Path) -> Path:
        rows = self.list_runs(full=True, limit=1_000_000)
        headers = tuple(
            "parameters" if name == "parameters_json" else name for name in FULL_COLUMNS
        )
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "benchmark_runs"
        sheet.append(headers)
        for row in reversed(rows):
            values = []
            for header in headers:
                value = row.get(header)
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False, sort_keys=True)
                values.append(value)
            sheet.append(values)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        output = output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(output)
        return output
