import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from lmcat.results import BenchmarkMetrics, ResultRepository, RunStart
from lmcat.web import WebServer, WebServerError, create_app, web_health_url


def _get(app, path: str, *, params: dict[str, str] | None = None) -> httpx.Response:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            return await client.get(path, params=params)

    return asyncio.run(request())


def _repository_with_run(path: Path) -> ResultRepository:
    repository = ResultRepository(path)
    run_id = repository.start_run(
        RunStart(
            benchmark="multi-round-qa",
            model="Qwen3-32B",
            base_url="http://127.0.0.1:8055/v1",
            parameters={"qps": 0.5},
            config_path="/tmp/config.yaml",
            source_commit="abc123",
        ),
        csv_path="/tmp/result.csv",
        log_path="/tmp/result.log",
    )
    repository.finish_run(
        run_id,
        BenchmarkMetrics(
            total_requests=20,
            actual_qps=0.49,
            input_tokens_per_second=1000.0,
            output_tokens_per_second=500.0,
            average_generation_throughput=25.0,
            average_ttft=0.12,
        ),
    )
    return repository


def test_dashboard_api_returns_filtered_summary_rows(tmp_path: Path):
    _repository_with_run(tmp_path / "lmcat.db")
    app = create_app(tmp_path / "lmcat.db")

    response = _get(app, "/api/runs", params={"model": "Qwen3-32B"})

    assert response.status_code == 200
    assert response.json()["rows"][0]["model"] == "Qwen3-32B"
    assert response.json()["rows"][0]["actual_qps"] == 0.49


def test_dashboard_health_and_page_are_available(tmp_path: Path):
    _repository_with_run(tmp_path / "lmcat.db")
    app = create_app(tmp_path / "lmcat.db")

    assert _get(app, "/healthz").json() == {"status": "ok"}
    response = _get(app, "/")
    assert response.status_code == 200
    assert "Benchmark results" in response.text
    assert "QPS overview" in response.text
    assert "TTFT overview" in response.text


def test_web_health_url_wraps_ipv6_hosts():
    assert web_health_url("::1", 8999) == "http://[::1]:8999/healthz"


def test_web_server_rejects_an_occupied_healthy_port(tmp_path: Path):
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    listener = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = threading.Thread(target=listener.serve_forever)
    thread.start()
    port = listener.server_address[1]
    server = WebServer(tmp_path / "lmcat.db", host="127.0.0.1", port=port)
    try:
        with pytest.raises(WebServerError, match="exited before becoming healthy"):
            server.start(timeout=1)
    finally:
        listener.shutdown()
        thread.join()
