"""Place a test command on an execution environment and keep it stoppable.

``local`` runs in this process tree. A host runs over SSH. A container runs
``docker exec`` on that host, still over SSH. The controller keeps the remote
pid so a later stop can reach the same process after the local supervisor is
gone.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from lmcat.execenv import ExecEnv, ProbeResult, env_slug, local_exec_env
from lmcat.paths import ensure_home


class ExecError(RuntimeError):
    """A command could not be placed on, inspected, or stopped in an environment."""


@dataclass(frozen=True)
class RemoteWorkload:
    """Identity of a test process running outside this machine."""

    exec_env: str
    pid: int
    user: str
    host: str
    container: str | None
    ssh_port: int
    pid_file: str
    csv_path: str


def ssh_argv(env: ExecEnv) -> list[str]:
    """Return the SSH prefix for a registered host or container."""
    if env.kind == "local":
        raise ExecError("local environment does not use ssh")
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=120",
        "-p",
        str(env.ssh_port),
        f"{env.user}@{env.host}",
    ]


def remote_exec_argv(env: ExecEnv, command: list[str]) -> list[str]:
    """Return SSH, or SSH plus ``docker exec``, followed by ``command``."""
    if env.container:
        return [*ssh_argv(env), "docker", "exec", "-i", env.container, *command]
    return [*ssh_argv(env), *command]


def launch_script(command: list[str], pid_file: str) -> str:
    """Shell script that records its pid, then replaces itself with ``command``."""
    checked = _remote_artifact(pid_file)
    parent = shlex.quote(str(Path(checked).parent))
    quoted_pid = shlex.quote(checked)
    executed = " ".join(shlex.quote(part) for part in command)
    return (
        "set -e\n"
        f"mkdir -p -- {parent}\n"
        f"echo $$ > {quoted_pid}\n"
        f"exec {executed}\n"
    )


def workload_path(home: Path, ref: str) -> Path:
    """State file that records the remote pid for one environment."""
    return ensure_home(home) / "run" / "workloads" / f"{env_slug(ref)}.json"


def publish_workload(home: Path, workload: RemoteWorkload) -> None:
    """Record a remote pid so stop can find it."""
    path = workload_path(home, workload.exec_env)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(asdict(workload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def load_workload(home: Path, ref: str) -> RemoteWorkload | None:
    """Return the recorded remote pid, if this environment has one."""
    path = workload_path(home, ref)
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return RemoteWorkload(
            exec_env=str(value["exec_env"]),
            pid=int(value["pid"]),
            user=str(value["user"]),
            host=str(value["host"]),
            container=value.get("container") or None,
            ssh_port=int(value.get("ssh_port", 22)),
            pid_file=str(value["pid_file"]),
            csv_path=str(value["csv_path"]),
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ExecError(f"invalid remote workload file: {path}") from exc


def clear_published(home: Path, ref: str) -> None:
    """Drop a recorded remote pid without signaling it."""
    workload_path(home, ref).unlink(missing_ok=True)


def stop_published(home: Path, ref: str, *, timeout: float = 5) -> None:
    """Signal a recorded remote process, then forget it."""
    workload = load_workload(home, ref)
    if workload is None:
        return
    executor = ProcessExecutor()
    executor.signal(workload, "TERM")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not executor.remote_alive(workload):
            clear_published(home, ref)
            return
        time.sleep(0.05)
    executor.signal(workload, "KILL")
    clear_published(home, ref)


class ProcessExecutor:
    """Start, fetch, and stop processes on an :class:`ExecEnv`."""

    def probe(self, env: ExecEnv, *, timeout: float = 15) -> ProbeResult:
        """Run ``true`` on the environment."""
        if env.kind == "local":
            local = local_exec_env()
            return ProbeResult(local.ref, True, "local executor")
        if not env.enabled:
            return ProbeResult(env.ref, False, "environment is disabled")
        try:
            self._run(remote_exec_argv(env, ["true"]), timeout=timeout)
        except ExecError as exc:
            return ProbeResult(env.ref, False, str(exc))
        where = env.container or env.host
        return ProbeResult(env.ref, True, f"reachable {where}")

    def open_remote(
        self,
        env: ExecEnv,
        command: list[str],
        *,
        pid_file: str,
        start_new_session: bool,
    ) -> subprocess.Popen[str]:
        """Run ``command`` on ``env`` and stream its stdout back to this process."""
        if env.kind == "local":
            raise ExecError("local execution does not open an ssh session")
        script = launch_script(command, pid_file)
        argv = remote_exec_argv(env, ["bash", "-s"])
        try:
            process = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=start_new_session,
            )
        except OSError as exc:
            raise ExecError(f"failed to start {env.ref}: {exc}") from exc
        try:
            assert process.stdin is not None
            process.stdin.write(script)
            process.stdin.close()
        except OSError as exc:
            process.kill()
            raise ExecError(f"failed to start {env.ref}: {exc}") from exc
        return process

    def read_pid(
        self, env: ExecEnv, pid_file: str, *, timeout: float = 2
    ) -> int | None:
        """Read the pid file written by :func:`launch_script`."""
        checked = _remote_artifact(pid_file)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                text = self._run(
                    remote_exec_argv(env, ["cat", checked]),
                    timeout=10,
                ).stdout.strip()
            except ExecError:
                time.sleep(0.05)
                continue
            if text.isdigit() and int(text) > 0:
                return int(text)
            time.sleep(0.05)
        return None

    def fetch(self, env: ExecEnv, remote_path: str, local_path: Path) -> None:
        """Copy a remote artifact, such as a benchmark CSV, onto this machine."""
        checked = _remote_artifact(remote_path)
        completed = self._run(
            remote_exec_argv(env, ["cat", checked]),
            timeout=120,
        )
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_text(completed.stdout, encoding="utf-8")

    def publish(self, home: Path, workload: RemoteWorkload) -> None:
        """Remember ``workload`` under the lmcat home."""
        publish_workload(home, workload)

    def clear_published(self, home: Path, ref: str) -> None:
        """Forget a remote pid without signaling it."""
        clear_published(home, ref)

    def stop_published(self, home: Path, ref: str) -> None:
        """Stop the remote process recorded for ``ref``."""
        stop_published(home, ref)

    def signal(self, workload: RemoteWorkload, signal_name: str) -> None:
        """Send ``TERM`` or ``KILL`` to a remote pid and its process group."""
        if signal_name not in {"TERM", "KILL"}:
            raise ExecError(f"unsupported signal: {signal_name}")
        pid = int(workload.pid)
        script = (
            f"kill -{signal_name} -- -{pid} 2>/dev/null || "
            f"kill -{signal_name} -- {pid} 2>/dev/null || true"
        )
        self._run(
            remote_exec_argv(
                _env_from_workload(workload), ["bash", "-lc", script]
            )
        )

    def remote_alive(self, workload: RemoteWorkload) -> bool:
        """Return whether the recorded remote pid still exists."""
        pid = int(workload.pid)
        completed = self._run(
            remote_exec_argv(
                _env_from_workload(workload),
                ["bash", "-lc", f"kill -0 -- {pid} 2>/dev/null"],
            ),
            check=False,
        )
        if completed.returncode == 0:
            return True
        if completed.returncode == 1:
            return False
        detail = (completed.stderr or completed.stdout or "").strip()
        raise ExecError(detail or f"could not inspect remote pid {pid}")

    def _run(
        self,
        argv: list[str],
        *,
        timeout: float = 30,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ExecError(str(exc)) from exc
        if check and completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            message = detail or f"command exited with code {completed.returncode}"
            raise ExecError(message)
        return completed


def _env_from_workload(workload: RemoteWorkload) -> ExecEnv:
    return ExecEnv(
        kind="container" if workload.container else "host",
        user=workload.user,
        host=workload.host,
        container=workload.container,
        ssh_port=workload.ssh_port,
    )


def _remote_artifact(path: str) -> str:
    parts = path.split("/")
    if not path.startswith("/tmp/lmcat/") or ".." in parts or path.endswith("/"):
        raise ExecError(f"refusing remote path: {path}")
    return path
