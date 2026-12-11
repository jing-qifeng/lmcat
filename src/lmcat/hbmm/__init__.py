"""HBM monitor shipped inside the lmcat package."""

from __future__ import annotations

import getpass
import json
import re
import socket
from pathlib import Path

_MACHINES_SECTION = re.compile(r"(?ms)^machines:.*\Z")
_MACHINE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def package_dir() -> Path:
    """Return the installed hbmm directory, including static files and probe.py."""
    return Path(__file__).resolve().parent


def example_config() -> Path:
    """Return the packaged sample config. It is not the live machine list."""
    return package_dir() / "config.example.yaml"


def ensure_runtime(home: Path) -> tuple[Path, Path]:
    """Create $LMCAT_HOME/hbmm and a writable config with no machines.

    The first site start copies collector settings from the packaged example
    and leaves ``machines`` empty. Machines are added on the web page.
    """
    root = home / "hbmm"
    root.mkdir(parents=True, exist_ok=True)
    config = root / "config.yaml"
    if not config.is_file():
        text = example_config().read_text(encoding="utf-8")
        seeded = _MACHINES_SECTION.sub("machines:\n", text, count=1)
        config.write_text(seeded, encoding="utf-8")
    return config, root / "hbm.db"


def collector_state_path(home: Path) -> Path:
    """Return the file that records whether collection is on."""
    return home / "hbmm" / "collector.json"


def collection_enabled(home: Path) -> bool:
    """Collection is on unless an operator turned it off.

    A missing file means on, which is the state right after install.
    """
    path = collector_state_path(home)
    if not path.is_file():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    if not isinstance(data, dict):
        return True
    return bool(data.get("enabled", True))


def set_collection_enabled(home: Path, enabled: bool) -> Path:
    """Persist the collection switch. A running ``lmcat serve`` reads it."""
    root = home / "hbmm"
    root.mkdir(parents=True, exist_ok=True)
    path = collector_state_path(home)
    path.write_text(
        json.dumps({"enabled": enabled}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


def collection_enabled_for_config(config_path: Path | str) -> bool:
    """Read the switch stored beside a hbmm config file."""
    return collection_enabled(Path(config_path).resolve().parent.parent)


def local_machine_spec() -> dict[str, object]:
    """Identity of the machine running lmcat, for the one-click add button."""
    host = socket.gethostname().split(".")[0]
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", host).strip("-") or "local"
    if not _MACHINE_NAME.fullmatch(name):
        name = "local"
    ip = "127.0.0.1"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        candidate = sock.getsockname()[0]
        if candidate:
            ip = candidate
    except OSError:
        pass
    finally:
        sock.close()
    user = getpass.getuser() or "root"
    return {"name": name, "ip": ip, "user": user, "local": True}
