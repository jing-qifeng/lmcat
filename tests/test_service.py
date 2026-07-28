from __future__ import annotations

import subprocess
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from lmcat.config import initialize_home, load_config
from lmcat.results import ResultRepository
from lmcat.service import DailyService, GitRepository, next_scheduled_time


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(path: Path, text: str) -> str:
    target = path / "value.txt"
    target.write_text(text, encoding="utf-8")
    git(path, "add", "value.txt")
    git(path, "commit", "-qm", text)
    return git(path, "rev-parse", "HEAD")


def test_repository_selects_head_first_then_unseen_commits_oldest_first(
    tmp_path: Path,
):
    repository_path = tmp_path / "LMCache-Ascend"
    repository_path.mkdir()
    git(repository_path, "init", "-q", "-b", "main")
    git(repository_path, "config", "user.email", "test@example.com")
    git(repository_path, "config", "user.name", "Test")
    first = commit(repository_path, "first")
    repository = GitRepository(repository_path, branch="main")

    assert repository.commits_after(None) == [first]

    second = commit(repository_path, "second")
    third = commit(repository_path, "third")

    assert repository.commits_after(first) == [second, third]


def test_checkout_is_restored_to_configured_branch(tmp_path: Path):
    repository_path = tmp_path / "LMCache-Ascend"
    repository_path.mkdir()
    git(repository_path, "init", "-q", "-b", "main")
    git(repository_path, "config", "user.email", "test@example.com")
    git(repository_path, "config", "user.name", "Test")
    head = commit(repository_path, "first")
    repository = GitRepository(repository_path, branch="main")

    repository.checkout_commit(head)
    assert git(repository_path, "branch", "--show-current") == ""

    repository.restore_branch()
    assert git(repository_path, "branch", "--show-current") == "main"


def test_ensure_submodule_recurse_sets_repository_local_config(tmp_path: Path):
    repository_path = tmp_path / "LMCache-Ascend"
    repository_path.mkdir()
    git(repository_path, "init", "-q", "-b", "main")
    repository = GitRepository(repository_path, branch="main")

    repository.ensure_submodule_recurse()

    assert (
        git(
            repository_path,
            "config",
            "--local",
            "--get",
            "--bool",
            "submodule.recurse",
        )
        == "true"
    )


def test_update_ensures_submodule_recurse_before_git_operations(
    tmp_path: Path, monkeypatch
):
    repository_path = tmp_path / "LMCache-Ascend"
    repository_path.mkdir()
    git(repository_path, "init", "-q", "-b", "main")
    repository = GitRepository(repository_path, branch="main")
    calls: list[object] = []
    monkeypatch.setattr(
        repository,
        "ensure_submodule_recurse",
        lambda: calls.append("ensure"),
        raising=False,
    )
    monkeypatch.setattr(
        repository,
        "_run",
        lambda *arguments: calls.append(arguments) or "head",
    )

    repository.update()

    assert calls[0] == "ensure"
    assert calls[1] == ("checkout", "main")


def test_next_schedule_uses_today_or_tomorrow():
    before = datetime(2026, 7, 27, 1, 30)
    after = datetime(2026, 7, 27, 2, 30)

    assert next_scheduled_time(before, "02:00") == datetime(2026, 7, 27, 2, 0)
    assert next_scheduled_time(after, "02:00") == datetime(2026, 7, 28, 2, 0)


def test_scheduler_exits_without_starting_cycle_when_shutdown_requested():
    service = DailyService.__new__(DailyService)
    service.config = SimpleNamespace(serve=SimpleNamespace(schedule="02:00"))
    calls: list[str] = []
    service.run_cycle = lambda: calls.append("cycle")
    shutdown = threading.Event()
    shutdown.set()

    service.run_forever(shutdown_event=shutdown)

    assert calls == []


def test_daily_cycle_stops_workload_tests_commits_and_restarts_busy(
    tmp_path: Path,
):
    config = load_config(initialize_home(tmp_path))
    events: list[str] = []

    class FakeGit:
        path = tmp_path

        def update(self):
            events.append("git:update")
            return "newest"

        def commits_after(self, previous):
            assert previous is None
            return ["older", "newest"]

        def checkout_commit(self, commit_id):
            events.append(f"git:checkout:{commit_id}")

        def restore_branch(self):
            events.append("git:restore")

        def clean_build(self):
            events.append("build:clean")

    class FakeBench:
        def stop(self):
            events.append("bench:stop")

        def start(self, _command, *, mode, allow_during_daily=False):
            events.append(f"bench:start:{mode}:{allow_during_daily}")

        def wait(self, *, timeout=None):
            events.append("bench:wait")
            return 0

    class FakeVLLM:
        def stop(self, *, timeout, force=False):
            events.append(f"vllm:stop:{force}")

        def start(self, _config, *, wait):
            events.append(f"vllm:start:{wait}")

    service = DailyService(
        config,
        repository=ResultRepository(tmp_path / "lmcat.db"),
        git_repository=FakeGit(),
        benchmark_manager=FakeBench(),
        vllm_manager=FakeVLLM(),
        command_runner=lambda command, cwd, log: events.append(f"command:{command[1]}"),
        commit_budget_seconds=0,
    )

    service.run_cycle()

    assert events[:3] == ["bench:stop", "vllm:stop:True", "git:update"]
    assert events.count("bench:start:finite:True") == 2
    assert events.count("bench:wait") == 2
    assert events[-2:] == [
        "vllm:start:False",
        "bench:start:busy:False",
    ]
