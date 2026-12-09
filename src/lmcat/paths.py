"""Filesystem layout for lmcat runtime data."""

from __future__ import annotations

import os
from pathlib import Path


def get_home() -> Path:
    """Return the lmcat home directory without creating it."""
    configured = os.environ.get("LMCAT_HOME")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".lmcat"


def ensure_home(home: Path | None = None) -> Path:
    """Create the stable runtime directory layout and return its root."""
    root = home or get_home()
    root.mkdir(parents=True, exist_ok=True)
    for name in ("logs", "run", "artifacts"):
        (root / name).mkdir(exist_ok=True)
    return root
