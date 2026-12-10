"""Execution environments that can run an lmcat test.

Physical machines are ``user@host``. Containers are ``user@host:container``,
where ``container`` is a Docker name or id on that machine. ``local`` is the
machine running this lmcat process and is always available.

The functions in this module are the catalog operations shared by the CLI and,
later, the MCP server. Test start/stop lives in :mod:`lmcat.runs`.
"""

from __future__ import annotations

import getpass
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from lmcat.paths import ensure_home

try:
    import fcntl
except ImportError:  # pragma: no cover - only Linux is supported
    fcntl = None


class ExecEnvError(ValueError):
    """An execution environment could not be parsed, stored, or resolved."""


_SPEC = re.compile(
    r"^(?P<user>[A-Za-z0-9_][A-Za-z0-9_.-]{0,31})"
    r"@"
    r"(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.-]{0,252}[A-Za-z0-9])?)"
    r"(?::(?P<container>[A-Za-z0-9][A-Za-z0-9_.-]{0,127}))?$"
)
_ALIAS = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_IPV4 = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}")


@dataclass(frozen=True)
class ExecEnv:
    """One place lmcat can execute a test command."""

    kind: str
    user: str
    host: str
    container: str | None = None
    alias: str | None = None
    ssh_port: int = 22
    note: str = ""
    enabled: bool = True

    @property
    def ref(self) -> str:
        """Canonical address: ``local``, ``user@host``, or ``user@host:container``."""
        if self.kind == "local":
            return "local"
        base = f"{self.user}@{self.host}"
        if self.container:
            return f"{base}:{self.container}"
        return base


@dataclass(frozen=True)
class ProbeResult:
    """Whether an environment accepted a trivial command."""

    ref: str
    ok: bool
    detail: str


def local_exec_env() -> ExecEnv:
    """Return the built-in environment for this lmcat process."""
    return ExecEnv(
        kind="local",
        user=getpass.getuser(),
        host="local",
        alias="local",
        note="this lmcat process",
    )


def env_slug(ref: str) -> str:
    """Return a filesystem-safe token for an environment ref."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", ref).strip("._")
    return (slug or "env")[:120]


def parse_exec_env(
    spec: str,
    *,
    alias: str | None = None,
    ssh_port: int = 22,
    note: str = "",
    enabled: bool = True,
) -> ExecEnv:
    """Parse ``user@host`` or ``user@host:container`` into an environment."""
    match = _SPEC.fullmatch(spec.strip())
    if match is None:
        raise ExecEnvError(
            "execution environment must look like user@host or user@host:container"
        )
    host = match.group("host")
    _validate_host(host)
    container = match.group("container")
    return ExecEnv(
        kind="container" if container else "host",
        user=match.group("user"),
        host=host,
        container=container,
        alias=_alias(alias),
        ssh_port=_ssh_port(ssh_port),
        note=_note(note),
        enabled=enabled,
    )


def list_exec_envs(home: Path) -> list[ExecEnv]:
    """Return ``local`` plus every registered environment."""
    with _catalog_lock(home):
        stored = _load(home)
    return [local_exec_env(), *stored]


def show_exec_env(home: Path, ref: str) -> ExecEnv:
    """Return one environment by canonical ref or alias."""
    key = ref.strip()
    if key == "" or key == "local":
        return local_exec_env()
    with _catalog_lock(home):
        found = _find(_load(home), key)
    if found is None:
        raise ExecEnvError(
            f"unknown execution environment: {key}; add it with lmcat env add"
        )
    return found


def resolve_exec_env(
    home: Path, ref: str | None, *, require_enabled: bool = False
) -> ExecEnv:
    """Resolve an empty value to ``local``, or look up a registered environment."""
    if ref is None or ref.strip() in {"", "local"}:
        return local_exec_env()
    env = show_exec_env(home, ref)
    if require_enabled and not env.enabled:
        raise ExecEnvError(f"execution environment is disabled: {env.ref}")
    return env


def add_exec_env(
    home: Path,
    spec: str,
    *,
    alias: str | None = None,
    ssh_port: int = 22,
    note: str = "",
) -> ExecEnv:
    """Register a host or container. The canonical ref must be unique."""
    env = parse_exec_env(spec, alias=alias, ssh_port=ssh_port, note=note)
    with _catalog_lock(home):
        current = _load(home)
        if any(item.ref == env.ref for item in current):
            raise ExecEnvError(f"execution environment already exists: {env.ref}")
        if env.alias is not None and any(item.alias == env.alias for item in current):
            raise ExecEnvError(f"alias already exists: {env.alias}")
        current.append(env)
        current.sort(key=lambda item: item.ref)
        _save(home, current)
    return env


def remove_exec_env(home: Path, ref: str) -> ExecEnv:
    """Unregister an environment. ``local`` cannot be removed."""
    key = ref.strip()
    if key in {"", "local"}:
        raise ExecEnvError("the local environment cannot be removed")
    with _catalog_lock(home):
        current = _load(home)
        found = _find(current, key)
        if found is None:
            raise ExecEnvError(f"unknown execution environment: {key}")
        _save(home, [item for item in current if item.ref != found.ref])
    return found


def probe_exec_env(home: Path, ref: str) -> ProbeResult:
    """Check that ``ref`` can execute a command."""
    env = show_exec_env(home, ref)
    from lmcat.executor import ProcessExecutor

    return ProcessExecutor().probe(env)


def _alias(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if text == "":
        return None
    if text == "local" or not _ALIAS.fullmatch(text):
        raise ExecEnvError(
            "alias must start with a letter and contain only letters, digits, "
            "'_', '.', and '-'"
        )
    return text


def _ssh_port(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 65535:
        raise ExecEnvError("ssh_port must be an integer from 1 through 65535")
    return value


def _note(value: str) -> str:
    text = value.strip()
    if len(text) > 500:
        raise ExecEnvError("note must be 500 characters or fewer")
    return text


def _validate_host(host: str) -> None:
    if _IPV4.fullmatch(host):
        if any(int(part) > 255 for part in host.split(".")):
            raise ExecEnvError(f"invalid IPv4 address: {host}")
        return
    for label in host.split("."):
        if not label or label.startswith("-") or label.endswith("-") or len(label) > 63:
            raise ExecEnvError(f"invalid host: {host}")


def _find(envs: list[ExecEnv], ref: str) -> ExecEnv | None:
    for env in envs:
        if env.ref == ref or env.alias == ref:
            return env
    return None


def _catalog_file(home: Path) -> Path:
    return ensure_home(home) / "exec-envs.json"


def _load(home: Path) -> list[ExecEnv]:
    path = _catalog_file(home)
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        records = payload["environments"]
        if not isinstance(records, list):
            raise TypeError
        return [_from_record(item) for item in records]
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ExecEnvError(f"invalid execution environment catalog: {path}") from exc


def _save(home: Path, envs: list[ExecEnv]) -> None:
    path = _catalog_file(home)
    temporary = path.with_suffix(".json.tmp")
    payload = {"environments": [_record(env) for env in envs]}
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _record(env: ExecEnv) -> dict[str, object]:
    return asdict(env)


def _from_record(value: object) -> ExecEnv:
    if not isinstance(value, dict):
        raise TypeError
    container = value.get("container") or None
    if container is not None and not isinstance(container, str):
        raise TypeError
    alias = value.get("alias") or None
    if alias is not None and not isinstance(alias, str):
        raise TypeError
    kind = "container" if container else "host"
    if kind == "host" and value.get("kind") not in {None, "host"}:
        raise TypeError
    return ExecEnv(
        kind=kind,
        user=str(value["user"]),
        host=str(value["host"]),
        container=container,
        alias=alias,
        ssh_port=_ssh_port(int(value.get("ssh_port", 22))),
        note=_note(str(value.get("note", ""))),
        enabled=bool(value.get("enabled", True)),
    )


@contextmanager
def _catalog_lock(home: Path) -> Iterator[None]:
    if fcntl is None:
        raise ExecEnvError("file locking is unavailable")
    path = ensure_home(home) / "run" / "exec-envs.lock"
    with path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
