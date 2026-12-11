"""Packaged demo databases and the switch that selects them."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

RESULTS_DEMO_NAME = "results-demo.db"
HBM_DEMO_NAME = "hbm-demo.db"
_LIVE_RESULTS_NAME = "lmcat.db"
_LIVE_HBM_NAME = "hbm.db"
_STATE_NAME = "demo.json"
_KINDS = ("results", "hbm")


class DemoError(RuntimeError):
    """A packaged demo database is missing or cannot be installed."""


def package_dir() -> Path:
    """Return the directory that ships the demo database files."""
    return Path(__file__).resolve().parent


def install_demo_databases(home: Path) -> tuple[Path, Path]:
    """Copy both packaged snapshots into lmcat home without overwriting."""
    return install_results_demo(home), install_hbm_demo(home)


def install_results_demo(home: Path) -> Path:
    """Copy the results snapshot to ``$LMCAT_HOME/results-demo.db``."""
    return _install(home / RESULTS_DEMO_NAME, RESULTS_DEMO_NAME)


def install_hbm_demo(home: Path) -> Path:
    """Copy the HBM snapshot to ``$LMCAT_HOME/hbmm/hbm-demo.db``."""
    return _install(home / "hbmm" / HBM_DEMO_NAME, HBM_DEMO_NAME)


def results_demo_enabled(home: Path) -> bool:
    """Return whether benchmark results read and write the demo snapshot."""
    return _enabled(home, "results")


def hbm_demo_enabled(home: Path) -> bool:
    """Return whether the site reads the HBM demo snapshot."""
    return _enabled(home, "hbm")


def set_results_demo(home: Path, enabled: bool) -> Path:
    """Select the results snapshot or the live ``lmcat.db``."""
    if enabled:
        install_results_demo(home)
    return _write_state(home, "results", enabled)


def set_hbm_demo(home: Path, enabled: bool) -> Path:
    """Select the HBM snapshot or the live ``hbmm/hbm.db``."""
    if enabled:
        install_hbm_demo(home)
    return _write_state(home, "hbm", enabled)


def results_database(home: Path) -> Path:
    """Return the benchmark database selected for this home."""
    if results_demo_enabled(home):
        return home / RESULTS_DEMO_NAME
    return home / _LIVE_RESULTS_NAME


def hbm_database(home: Path) -> Path:
    """Return the HBM sample database selected for this home."""
    if hbm_demo_enabled(home):
        return home / "hbmm" / HBM_DEMO_NAME
    return home / "hbmm" / _LIVE_HBM_NAME


def describe_hbm_snapshot(path: Path) -> str | None:
    """Summarize machine names and the sample date span, when readable."""
    if not path.is_file():
        return None
    try:
        with sqlite3.connect(path) as connection:
            machines = [
                str(row[0])
                for row in connection.execute(
                    "SELECT DISTINCT machine FROM samples ORDER BY machine"
                )
            ]
            span = connection.execute("SELECT MIN(ts), MAX(ts) FROM samples").fetchone()
    except sqlite3.Error:
        return None
    if not machines or span is None or span[0] is None or span[1] is None:
        return None
    start = datetime.fromtimestamp(int(span[0])).date().isoformat()
    end = datetime.fromtimestamp(int(span[1])).date().isoformat()
    return f"Machines: {', '.join(machines)}. Samples from {start} through {end}."


def _install(destination: Path, name: str) -> Path:
    source = package_dir() / name
    if not source.is_file() or source.stat().st_size == 0:
        raise DemoError(f"packaged demo database is missing: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and destination.stat().st_size > 0:
        return destination
    temporary = destination.with_name(destination.name + ".tmp")
    shutil.copyfile(source, temporary)
    temporary.replace(destination)
    return destination


def _state_path(home: Path) -> Path:
    return home / _STATE_NAME


def _read_state(home: Path) -> dict[str, bool]:
    path = _state_path(home)
    if not path.is_file():
        return {kind: False for kind in _KINDS}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {kind: False for kind in _KINDS}
    if not isinstance(data, dict):
        return {kind: False for kind in _KINDS}
    return {kind: bool(data.get(kind, False)) for kind in _KINDS}


def _enabled(home: Path, kind: str) -> bool:
    return _read_state(home)[kind]


def _write_state(home: Path, kind: str, enabled: bool) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    state = _read_state(home)
    state[kind] = enabled
    path = _state_path(home)
    path.write_text(json.dumps(state) + "\n", encoding="utf-8")
    return path
