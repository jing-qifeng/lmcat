from __future__ import annotations

import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from lmcat.execenv import local_exec_env, parse_exec_env
from lmcat.executor import (
    ProcessExecutor,
    RemoteWorkload,
    launch_script,
    load_workload,
    publish_workload,
    remote_exec_argv,
    stop_published,
)


def test_host_command_is_ssh_without_docker():
    env = parse_exec_env("root@10.0.0.8", ssh_port=2222)

    argv = remote_exec_argv(env, ["true"])

    assert argv[0] == "ssh"
    assert "docker" not in argv
    assert "-p" in argv
    assert argv[argv.index("-p") + 1] == "2222"
    assert "root@10.0.0.8" in argv
    assert argv[-1] == "true"


def test_container_command_runs_docker_exec_over_ssh():
    env = parse_exec_env("root@10.0.0.8:lmcache")

    argv = remote_exec_argv(env, ["bash", "-s"])

    assert argv[-6:] == ["docker", "exec", "-i", "lmcache", "bash", "-s"]
    assert argv[0] == "ssh"


def test_launch_script_records_pid_then_execs():
    directory = Path("/tmp/lmcat") / f"pytest-{uuid.uuid4().hex}"
    directory.mkdir(parents=True)
    pid_file = directory / "pid"
    script = launch_script(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        str(pid_file),
    )
    process = subprocess.Popen(
        ["bash", "-s"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert process.stdin is not None
        process.stdin.write(script)
        process.stdin.close()
        for _ in range(50):
            if pid_file.is_file() and pid_file.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.02)
        assert int(pid_file.read_text(encoding="utf-8").strip()) == process.pid
    finally:
        process.kill()
        process.wait(timeout=2)
        shutil.rmtree(directory, ignore_errors=True)


def test_probe_local_does_not_use_ssh():
    result = ProcessExecutor().probe(local_exec_env())

    assert result.ok
    assert result.ref == "local"
    assert "local" in result.detail


def test_stop_published_is_a_no_op_without_a_record(tmp_path: Path):
    stop_published(tmp_path, "root@10.0.0.8")


def test_publish_round_trip(tmp_path: Path):
    workload = RemoteWorkload(
        exec_env="root@10.0.0.8:box",
        pid=42,
        user="root",
        host="10.0.0.8",
        container="box",
        ssh_port=22,
        pid_file="/tmp/lmcat/abc.pid",
        csv_path="/tmp/lmcat/abc.csv",
    )

    publish_workload(tmp_path, workload)

    assert load_workload(tmp_path, workload.exec_env) == workload
    ProcessExecutor().clear_published(tmp_path, workload.exec_env)
    assert load_workload(tmp_path, workload.exec_env) is None
