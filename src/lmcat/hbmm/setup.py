"""Environment setup that runs after a machine is added on the site."""

from __future__ import annotations

import threading

_lock = threading.Lock()
_jobs: dict[str, dict[str, str]] = {}


def status(name: str) -> dict[str, str]:
    """Return the latest setup result for one machine."""
    with _lock:
        job = _jobs.get(name)
        if job is None:
            return {"state": "idle", "detail": ""}
        return dict(job)


def begin(machine: dict, cfg: dict) -> dict[str, str]:
    """Start setup for a machine that was just saved.

    The local host is sampled directly, so its setup finishes immediately.
    A remote host gets the collector agent in the background.
    """
    name = str(machine["name"])
    if machine.get("local"):
        job = {"state": "ready", "detail": "本机直接采集，不部署 agent"}
        with _lock:
            _jobs[name] = job
        return dict(job)
    job = {"state": "running", "detail": "正在初始化采集环境"}
    with _lock:
        _jobs[name] = dict(job)
    threading.Thread(
        target=_remote,
        args=(machine, cfg),
        name=f"hbmm-init-{name}",
        daemon=True,
    ).start()
    return dict(job)


def _remote(machine: dict, cfg: dict) -> None:
    name = str(machine["name"])
    try:
        from lmcat.hbmm.deploy import deploy_machine

        row = deploy_machine(machine, cfg)
        health = str(row.get("health") or "")
        job = {
            "state": "ready" if health.startswith("ok") else "failed",
            "detail": health or str(row.get("service") or ""),
        }
    except Exception as exc:  # noqa: BLE001
        job = {"state": "failed", "detail": str(exc)}
    with _lock:
        _jobs[name] = job
