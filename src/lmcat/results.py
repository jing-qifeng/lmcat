"""SQLite-backed benchmark result storage."""

from __future__ import annotations

import csv
import json
import sqlite3
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook

SCHEMA_VERSION = 3
_LEGACY_SCHEMA_VERSION = 2

FULL_COLUMNS = (
    "id",
    "uuid",
    "started_at",
    "finished_at",
    "status",
    "benchmark",
    "model",
    "base_url",
    "source_commit",
    "lmcache_version",
    "config_path",
    "parameters_json",
    "vllm_command_json",
    "vllm_env_json",
    "benchmark_command_json",
    "csv_path",
    "log_path",
    "error",
    "total_requests",
    "actual_qps",
    "input_tokens_per_second",
    "output_tokens_per_second",
    "average_generation_throughput",
    "average_ttft",
    "average_tpot_ms",
)

SUMMARY_COLUMNS = (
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
)

EXPORT_JSON_HEADERS = {
    "parameters_json": "parameters",
    "vllm_command_json": "vllm_command",
    "vllm_env_json": "vllm_env",
    "benchmark_command_json": "benchmark_command",
}


@dataclass(frozen=True)
class RunStart:
    benchmark: str
    model: str
    base_url: str
    parameters: dict[str, Any]
    config_path: str
    source_commit: str | None = None
    lmcache_version: str | None = None
    vllm_command: list[str] | None = None
    vllm_env: dict[str, str] | None = None
    benchmark_command: list[str] | None = None


@dataclass(frozen=True)
class BenchmarkMetrics:
    total_requests: int
    actual_qps: float
    input_tokens_per_second: float
    output_tokens_per_second: float
    average_generation_throughput: float
    average_ttft: float
    average_tpot_ms: float = 0.0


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
                    uuid TEXT NOT NULL UNIQUE,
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
                """
            )
            row = connection.execute(
                "SELECT version FROM schema_meta LIMIT 1"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO schema_meta(version) VALUES (?)", (SCHEMA_VERSION,)
                )
            elif row["version"] == _LEGACY_SCHEMA_VERSION:
                self._upgrade_legacy_runs(connection)
            elif row["version"] != SCHEMA_VERSION:
                raise RuntimeError(
                    f"unsupported database schema version: {row['version']}"
                )

    def _upgrade_legacy_runs(self, connection: sqlite3.Connection) -> None:
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(benchmark_runs)")
        }
        if "uuid" not in columns:
            connection.execute("ALTER TABLE benchmark_runs ADD COLUMN uuid TEXT")
        missing = connection.execute(
            "SELECT id FROM benchmark_runs WHERE uuid IS NULL OR uuid = ''"
        ).fetchall()
        for item in missing:
            connection.execute(
                "UPDATE benchmark_runs SET uuid = ? WHERE id = ?",
                (str(uuid.uuid4()), int(item["id"])),
            )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_benchmark_runs_uuid "
            "ON benchmark_runs(uuid)"
        )
        connection.execute(
            "UPDATE schema_meta SET version = ?", (SCHEMA_VERSION,)
        )

    def start_run(self, run: RunStart, *, csv_path: str, log_path: str) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO benchmark_runs (
                    uuid, started_at, status, benchmark, model, base_url,
                    source_commit, lmcache_version, config_path, parameters_json,
                    vllm_command_json, vllm_env_json, benchmark_command_json,
                    csv_path, log_path
                ) VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    _now(),
                    run.benchmark,
                    run.model,
                    run.base_url,
                    run.source_commit,
                    run.lmcache_version,
                    run.config_path,
                    json.dumps(run.parameters, ensure_ascii=False, sort_keys=True),
                    json.dumps(run.vllm_command or [], ensure_ascii=False),
                    json.dumps(run.vllm_env or {}, ensure_ascii=False, sort_keys=True),
                    json.dumps(run.benchmark_command or [], ensure_ascii=False),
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
                    average_ttft = ?,
                    average_tpot_ms = ?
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
                    values["average_tpot_ms"],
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

    def list_runs(
        self,
        *,
        full: bool,
        limit: int = 50,
        benchmark: str | None = None,
        model: str | None = None,
        status: str | None = None,
        source_commit: str | None = None,
        started_after: str | None = None,
        started_before: str | None = None,
    ) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        columns = FULL_COLUMNS if full else SUMMARY_COLUMNS
        filters = {
            "benchmark": benchmark,
            "model": model,
            "status": status,
        }
        clauses = [f"{column} = ?" for column, value in filters.items() if value]
        values = [value for value in filters.values() if value]
        if source_commit:
            clauses.append("source_commit LIKE ?")
            values.append(f"{source_commit}%")
        if started_after:
            clauses.append("started_at >= ?")
            values.append(started_after)
        if started_before:
            clauses.append("started_at <= ?")
            values.append(started_before)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        query = (
            f"SELECT {', '.join(columns)} FROM benchmark_runs{where} "
            "ORDER BY id DESC LIMIT ?"
        )
        with self._connect() as connection:
            rows = connection.execute(query, (*values, limit)).fetchall()
        result = [dict(row) for row in rows]
        if full:
            for row in result:
                row["parameters"] = json.loads(row.pop("parameters_json"))
                row["vllm_command"] = json.loads(row.pop("vllm_command_json"))
                row["vllm_env"] = json.loads(row.pop("vllm_env_json"))
                row["benchmark_command"] = json.loads(row.pop("benchmark_command_json"))
        return result

    def filter_values(self) -> dict[str, list[str]]:
        fields = ("benchmark", "model", "status", "source_commit")
        with self._connect() as connection:
            return {
                field: [
                    str(row[field])
                    for row in connection.execute(
                        f"SELECT DISTINCT {field} FROM benchmark_runs "
                        f"WHERE {field} IS NOT NULL ORDER BY {field}"
                    )
                ]
                for field in fields
            }

    def latest_source_commit(self) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT source_commit
                FROM benchmark_runs
                WHERE source_commit IS NOT NULL
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
        return str(row["source_commit"]) if row is not None else None

    def export_xlsx(self, output: Path) -> Path:
        rows = self.list_runs(full=True, limit=1_000_000)
        headers = tuple(EXPORT_JSON_HEADERS.get(name, name) for name in FULL_COLUMNS)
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

    def export_csv(self, output: Path) -> Path:
        rows = self.list_runs(full=True, limit=1_000_000)
        headers = tuple(EXPORT_JSON_HEADERS.get(name, name) for name in FULL_COLUMNS)
        output = output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", newline="", encoding="utf-8") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=headers)
            writer.writeheader()
            for row in reversed(rows):
                writer.writerow(
                    {
                        header: (
                            json.dumps(value, ensure_ascii=False, sort_keys=True)
                            if isinstance(value, (dict, list))
                            else value
                        )
                        for header, value in row.items()
                    }
                )
        return output
