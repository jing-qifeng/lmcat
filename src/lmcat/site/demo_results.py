"""Synthetic benchmark rows so the results page can be reviewed without NPUs."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lmcat.results import BenchmarkMetrics, ResultRepository, RunStart

# status, qps, ttft seconds, tpot ms, input tok/s, output tok/s, gen tok/s, requests
_SERIES: tuple[tuple[str, float, float, float, float, float, float, int], ...] = (
    ("succeeded", 0.41, 1.82, 48.0, 2100, 860, 42, 1480),
    ("succeeded", 0.44, 1.71, 46.2, 2260, 910, 44, 1560),
    ("failed", 0, 0, 0, 0, 0, 0, 0),
    ("succeeded", 0.47, 1.55, 44.1, 2410, 980, 47, 1690),
    ("succeeded", 0.49, 1.48, 42.6, 2520, 1040, 49, 1760),
    ("succeeded", 0.52, 1.36, 40.4, 2680, 1120, 52, 1870),
    ("succeeded", 0.50, 1.41, 41.8, 2590, 1080, 50, 1800),
    ("succeeded", 0.55, 1.22, 38.5, 2840, 1210, 55, 1980),
    ("failed", 0, 0, 0, 0, 0, 0, 0),
    ("succeeded", 0.58, 1.11, 36.2, 3010, 1290, 58, 2090),
    ("succeeded", 0.61, 1.02, 34.4, 3180, 1360, 61, 2200),
    ("succeeded", 0.63, 0.96, 33.1, 3290, 1420, 63, 2270),
    ("running", 0, 0, 0, 0, 0, 0, 0),
)

_FAILURES = {
    2: "vLLM did not become ready before startup_timeout",
    8: "benchmark worker exited with code 1",
}


def seed_demo_results(path: Path) -> None:
    """Insert one illustrative series when the database has no runs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    repository = ResultRepository(path)
    if repository.list_runs(full=False, limit=1):
        return
    origin = datetime.now(timezone.utc) - timedelta(days=len(_SERIES) - 1)
    for index, row in enumerate(_SERIES):
        status, qps, ttft, tpot, input_tps, output_tps, gen_tps, requests = row
        started = origin + timedelta(days=index, hours=2)
        commit = f"d10000{index:02d}"
        run_id = repository.start_run(
            RunStart(
                benchmark="multi-round-qa",
                model="Qwen3-32B",
                base_url="http://127.0.0.1:8055/v1",
                parameters={
                    "num_users": 100,
                    "num_rounds": 20,
                    "qps": 0.5,
                    "shared_system_prompt": 1000,
                    "user_history_prompt": 500,
                    "answer_len": 500,
                    "time": 3600,
                },
                config_path="demo",
                source_commit=commit,
                lmcache_version="demo",
                vllm_command=[
                    "vllm",
                    "serve",
                    "/workspace/models/Qwen3-32B",
                    "--port",
                    "8055",
                ],
                vllm_env={"OMP_NUM_THREADS": "8"},
                benchmark_command=[
                    "python3",
                    "multi-round-qa.py",
                    "--model",
                    "Qwen3-32B",
                ],
            ),
            csv_path=f"artifacts/demo-{commit}.csv",
            log_path=f"logs/demo-{commit}.log",
        )
        if status == "succeeded":
            repository.finish_run(
                run_id,
                BenchmarkMetrics(
                    total_requests=requests,
                    actual_qps=qps,
                    input_tokens_per_second=input_tps,
                    output_tokens_per_second=output_tps,
                    average_generation_throughput=gen_tps,
                    average_ttft=ttft,
                    average_tpot_ms=tpot,
                ),
            )
            finished = (started + timedelta(minutes=52)).isoformat()
        elif status == "failed":
            repository.fail_run(run_id, _FAILURES[index])
            finished = (started + timedelta(minutes=12)).isoformat()
        else:
            finished = None
        with sqlite3.connect(path) as connection:
            connection.execute(
                """
                UPDATE benchmark_runs
                SET started_at = ?, finished_at = ?
                WHERE id = ?
                """,
                (started.isoformat(), finished, run_id),
            )
