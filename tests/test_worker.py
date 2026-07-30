import sys
from pathlib import Path
from types import SimpleNamespace

from lmcat import worker
from lmcat.config import initialize_home


def test_scheduler_worker_stops_web_server_after_shutdown(monkeypatch, tmp_path: Path):
    config_path = initialize_home(tmp_path)
    events: list[str] = []

    class FakeWebServer:
        def __init__(self, _database_path, *, host: str, port: int):
            assert host == "0.0.0.0"
            assert port == 8999

        def start(self):
            events.append("web:start")

        def stop(self):
            events.append("web:stop")

    class FakeDailyService:
        def __init__(self, _config):
            pass

        def run_forever(self, *, shutdown_event):
            events.append("schedule:run")
            shutdown_event.set()

    monkeypatch.setattr(worker, "WebServer", FakeWebServer)
    monkeypatch.setitem(
        sys.modules,
        "lmcat.service",
        SimpleNamespace(DailyService=FakeDailyService, ServiceError=RuntimeError),
    )

    assert worker.run_serve_worker(config_path, once=False) == 0
    assert events == ["web:start", "schedule:run", "web:stop"]


def test_now_worker_runs_cycle_then_continues_scheduler(monkeypatch, tmp_path: Path):
    config_path = initialize_home(tmp_path)
    events: list[str] = []

    class FakeWebServer:
        def __init__(self, _database_path, *, host: str, port: int):
            pass

        def start(self):
            events.append("web:start")

        def stop(self):
            events.append("web:stop")

    class FakeDailyService:
        def __init__(self, _config):
            pass

        def run_cycle(self):
            events.append("cycle:run")

        def run_forever(self, *, shutdown_event):
            events.append("schedule:run")
            shutdown_event.set()

    monkeypatch.setattr(worker, "WebServer", FakeWebServer)
    monkeypatch.setitem(
        sys.modules,
        "lmcat.service",
        SimpleNamespace(DailyService=FakeDailyService, ServiceError=RuntimeError),
    )

    assert worker.run_serve_worker(config_path, once=False, now=True) == 0
    assert events == [
        "web:start",
        "cycle:run",
        "schedule:run",
        "web:stop",
    ]


def test_now_worker_continues_scheduler_after_immediate_cycle_failure(
    monkeypatch, tmp_path: Path
):
    config_path = initialize_home(tmp_path)
    events: list[str] = []

    class FakeWebServer:
        def __init__(self, _database_path, *, host: str, port: int):
            pass

        def start(self):
            events.append("web:start")

        def stop(self):
            events.append("web:stop")

    class FakeDailyService:
        def __init__(self, _config):
            pass

        def run_cycle(self):
            events.append("cycle:failed")
            raise FakeServiceError("build failed")

        def run_forever(self, *, shutdown_event):
            events.append("schedule:run")
            shutdown_event.set()

    class FakeServiceError(RuntimeError):
        pass

    monkeypatch.setattr(worker, "WebServer", FakeWebServer)
    monkeypatch.setitem(
        sys.modules,
        "lmcat.service",
        SimpleNamespace(DailyService=FakeDailyService, ServiceError=FakeServiceError),
    )

    assert worker.run_serve_worker(config_path, once=False, now=True) == 0
    assert events == [
        "web:start",
        "cycle:failed",
        "schedule:run",
        "web:stop",
    ]
