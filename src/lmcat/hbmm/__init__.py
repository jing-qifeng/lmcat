"""HBM monitor shipped inside the lmcat package."""

from __future__ import annotations

import re
from pathlib import Path

_MACHINES_SECTION = re.compile(r"(?ms)^machines:.*\Z")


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
