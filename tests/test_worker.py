import sys
from pathlib import Path
from types import SimpleNamespace

from lmcat import worker
from lmcat.config import initialize_home
from lmcat.execenv import add_exec_env


def test_scheduler_worker_does_not_open_the_site(monkeypatch, tmp_path: Path):
    config_path = initialize_home(tmp_path)
    events: list[str] = []

    class FakeWebServer:
        def __init__(self, *_args, **_kwargs):
            events.append("web")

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
    assert events == ["schedule:run"]


def test_web_worker_starts_site_and_stops_it_on_shutdown(monkeypatch, tmp_path: Path):
    config_path = initialize_home(tmp_path)
    events: list[str] = []

    class FakeWebServer:
        def __init__(self, _home, *, host: str, port: int):
            assert host == "0.0.0.0"
            assert port == 8999
            self.thread = SimpleNamespace(ident=1)

        def start(self):
            events.append("web:start")

        def stop(self):
            events.append("web:stop")

    monkeypatch.setattr(worker, "WebServer", FakeWebServer)
    monkeypatch.setattr(
        worker.threading.Event,
        "wait",
        lambda self: events.append("web:wait"),
    )

    assert worker.run_web_worker(config_path) == 0
    assert events == ["web:start", "web:wait", "web:stop"]


def test_now_worker_runs_cycle_then_continues_scheduler(monkeypatch, tmp_path: Path):
    config_path = initialize_home(tmp_path)
    events: list[str] = []

    class FakeDailyService:
        def __init__(self, _config):
            pass

        def run_cycle(self):
            events.append("cycle:run")

        def run_forever(self, *, shutdown_event):
            events.append("schedule:run")
            shutdown_event.set()

    monkeypatch.setitem(
        sys.modules,
        "lmcat.service",
        SimpleNamespace(DailyService=FakeDailyService, ServiceError=RuntimeError),
    )

    assert worker.run_serve_worker(config_path, once=False, now=True) == 0
    assert events == ["cycle:run", "schedule:run"]


def test_now_worker_continues_scheduler_after_immediate_cycle_failure(
    monkeypatch, tmp_path: Path
):
    config_path = initialize_home(tmp_path)
    events: list[str] = []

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

    monkeypatch.setitem(
        sys.modules,
        "lmcat.service",
        SimpleNamespace(DailyService=FakeDailyService, ServiceError=FakeServiceError),
    )

    assert worker.run_serve_worker(config_path, once=False, now=True) == 0
    assert events == ["cycle:failed", "schedule:run"]


def test_benchmark_worker_command_carries_exec_env():
    command = worker.benchmark_worker_command(
        Path("/tmp/lmcat-config.yaml"),
        mode="finite",
        exec_env="root@10.0.0.2",
    )

    assert command[command.index("--exec-env") + 1] == "root@10.0.0.2"


def test_benchmark_worker_command_omits_empty_exec_env():
    command = worker.benchmark_worker_command(
        Path("/tmp/lmcat-config.yaml"), mode="finite"
    )

    assert "--exec-env" not in command


def test_remote_busy_does_not_start_local_vllm(monkeypatch, tmp_path: Path):
    config_path = initialize_home(tmp_path)
    add_exec_env(tmp_path, "root@10.0.0.8", alias="hwb8")
    seen: list[str] = []

    class FakeVLLM:
        def __init__(self, _home):
            seen.append("vllm")

        def status(self, _config):
            return SimpleNamespace(endpoint_ready=False, process_alive=False)

        def start(self, _config, *, wait):
            seen.append("start")

    class FakeRunner:
        def run(self, **kwargs):
            seen.append(kwargs["exec_env"].ref)
            return SimpleNamespace()

    monkeypatch.setattr(worker, "VLLMProcessManager", FakeVLLM)
    monkeypatch.setattr(worker, "create_runner", lambda *_args, **_kwargs: FakeRunner())

    assert (
        worker.run_benchmark_worker(
            config_path, mode="busy", benchmark=None, exec_env="hwb8"
        )
        == 0
    )
    assert seen == ["root@10.0.0.8"]


def test_unknown_exec_env_fails_the_worker(tmp_path: Path):
    config_path = initialize_home(tmp_path)

    assert (
        worker.run_benchmark_worker(
            config_path, mode="finite", benchmark=None, exec_env="root@10.9.9.9"
        )
        == 1
    )
