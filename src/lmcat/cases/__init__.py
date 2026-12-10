"""Benchmark cases stored as YAML files.

A case is one parameter combination for a benchmark kind. Built-in cases ship
with lmcat. A file of the same name under ``$LMCAT_HOME/cases`` replaces the
built-in one. ``cases/default`` stores the selected case name. Runs with no
explicit case use that default; with no default, they keep using the
``benchmark:`` section of config.yaml.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

from lmcat.config import BenchmarkConfig, Config, ConfigError, parse_benchmark
from lmcat.paths import ensure_home

_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_SKIP_KEYS = frozenset({"name", "description"})


class CaseError(ValueError):
    """A benchmark case could not be read, selected, or stored."""


@dataclass(frozen=True)
class BenchmarkCase:
    """One named YAML that can be selected as ``lmcat bench``."""

    name: str
    description: str
    origin: str
    path: Path
    benchmark: BenchmarkConfig


def builtin_directory() -> Path:
    """Return the directory of cases shipped with lmcat."""
    return Path(__file__).resolve().parent


def user_directory(home: Path) -> Path:
    """Return the directory of user-managed cases."""
    return ensure_home(home) / "cases"


def list_cases(home: Path) -> list[BenchmarkCase]:
    """Return every case. A user file hides the built-in file of the same name."""
    found: dict[str, BenchmarkCase] = {}
    for path in _yaml_files(builtin_directory()):
        found[path.stem] = load_case_file(path, origin="builtin")
    directory = user_directory(home)
    if directory.is_dir():
        for path in _yaml_files(directory):
            found[path.stem] = load_case_file(path, origin="user")
    default = get_default_name(home)
    return sorted(found.values(), key=lambda case: (case.name != default, case.name))


def show_case(home: Path, name: str) -> BenchmarkCase:
    """Return one case by name."""
    key = _validate_name(name)
    for case in list_cases(home):
        if case.name == key:
            return case
    raise CaseError(f"unknown benchmark case: {key}")


def get_default_name(home: Path) -> str | None:
    """Return the selected case name, or None when config.yaml should be used."""
    path = user_directory(home) / "default"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8").strip()
    return text or None


def set_default_case(home: Path, name: str) -> BenchmarkCase:
    """Select the case used when a run does not name one."""
    case = show_case(home, name)
    path = user_directory(home) / "default"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(case.name + "\n", encoding="utf-8")
    return case


def unset_default_case(home: Path) -> None:
    """Forget the selected case so runs use config.yaml again."""
    (user_directory(home) / "default").unlink(missing_ok=True)


def resolve_case_name(home: Path, name: str | None) -> str | None:
    """Resolve an explicit name or the default. None means config.yaml."""
    chosen = name.strip() if name else get_default_name(home)
    if not chosen:
        return None
    return show_case(home, chosen).name


def resolve_case(home: Path, name: str | None) -> BenchmarkCase | None:
    """Return the case a run should use, or None to keep config.yaml."""
    chosen = resolve_case_name(home, name)
    if chosen is None:
        return None
    return show_case(home, chosen)


def apply_case(config: Config, case: BenchmarkCase) -> Config:
    """Replace the benchmark section, keeping a config-only source repository."""
    benchmark = case.benchmark
    if benchmark.source_repository is None:
        benchmark = replace(
            benchmark, source_repository=config.benchmark.source_repository
        )
    return replace(config, benchmark=benchmark)


def import_case(home: Path, source: Path) -> BenchmarkCase:
    """Copy a YAML file into the user catalog. The file stem is the case name."""
    path = source.expanduser()
    if path.suffix not in {".yaml", ".yml"}:
        raise CaseError("a benchmark case file must end in .yaml or .yml")
    if not path.is_file():
        raise CaseError(f"case file does not exist: {path}")
    case = load_case_file(path, origin="user")
    destination = user_directory(home) / f"{case.name}.yaml"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise CaseError(
            f"benchmark case already exists: {case.name}; remove it before importing"
        )
    destination.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    return show_case(home, case.name)


def remove_case(home: Path, name: str) -> str:
    """Delete a user case. Built-in cases stay available."""
    key = _validate_name(name)
    user_path = user_directory(home) / f"{key}.yaml"
    builtin_path = builtin_directory() / f"{key}.yaml"
    if not user_path.is_file():
        if builtin_path.is_file():
            raise CaseError(f"{key} is built in and cannot be removed")
        raise CaseError(f"unknown benchmark case: {key}")
    user_path.unlink()
    builtin_remains = builtin_path.is_file()
    if get_default_name(home) == key and not builtin_remains:
        unset_default_case(home)
        return f"Removed {key} and cleared the default"
    if builtin_remains:
        return f"Removed user case {key}; the built-in case remains"
    return f"Removed {key}"


def seed_case_catalog(home: Path) -> None:
    """Copy built-in cases into the home and select multi-round-qa."""
    directory = user_directory(home)
    directory.mkdir(parents=True, exist_ok=True)
    for path in _yaml_files(builtin_directory()):
        destination = directory / path.name
        if not destination.exists():
            destination.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    default = directory / "default"
    if not default.exists():
        default.write_text("multi-round-qa\n", encoding="utf-8")


def load_case_file(path: Path, *, origin: str) -> BenchmarkCase:
    """Parse one case YAML. Its file stem is the case name."""
    if origin not in {"builtin", "user"}:
        raise CaseError(f"unknown case origin: {origin}")
    name = _validate_name(path.stem)
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CaseError(f"cannot read {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise CaseError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(loaded, dict):
        raise CaseError(f"{path.name} must be a YAML mapping")
    declared = loaded.get("name", name)
    if declared != name:
        raise CaseError(
            f"{path.name} declares name {declared!r}; rename the file or the name"
        )
    description = str(loaded.get("description", "")).strip()
    if len(description) > 200:
        raise CaseError("description must be 200 characters or fewer")
    payload = {key: value for key, value in loaded.items() if key not in _SKIP_KEYS}
    try:
        benchmark = parse_benchmark(payload, section=name)
    except ConfigError as exc:
        raise CaseError(str(exc)) from exc
    return BenchmarkCase(
        name=name,
        description=description,
        origin=origin,
        path=path,
        benchmark=benchmark,
    )


def _yaml_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        path
        for path in directory.iterdir()
        if path.is_file() and path.suffix == ".yaml" and path.stem != "default"
    )


def _validate_name(name: str) -> str:
    text = name.strip()
    if not _NAME.fullmatch(text):
        raise CaseError(
            "case name must be lowercase and contain only letters, digits, '.', '_' "
            "and '-'"
        )
    return text
