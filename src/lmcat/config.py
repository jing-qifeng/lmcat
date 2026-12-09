"""YAML configuration loading and validation."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import time as wall_time
from math import isfinite
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from lmcat.paths import ensure_home, get_home

DEFAULT_LMCACHE_CONFIG = """\
max_local_cpu_size: 100
enable_blending: False
local_cpu: true
chunk_size: 256
"""

DEFAULT_CONFIG = """\
# lmcat manages this command as a background process. Do not add nohup or '&'.
vllm:
  command:
    - vllm
    - serve
    - /workspace/models/Qwen3-32B
    - --host
    - 0.0.0.0
    - --data-parallel-size
    - "1"
    - --tensor-parallel-size
    - "8"
    - --trust-remote-code
    - --max-num-batched-tokens
    - "8096"
    - --port
    - "8055"
    - --served-model-name
    - Qwen3-32B
    - --max-num-seqs
    - "32"
    - --gpu-memory-utilization
    - "0.88"
    - --kv-transfer-config
    - '{"kv_connector":"LMCacheAscendConnector","kv_role":"kv_both"}'
  env:
    HCCL_OP_EXPANSION_MODE: AIV
    OMP_PROC_BIND: "false"
    OMP_NUM_THREADS: "8"
    HCCL_BUFFSIZE: "1024"
    PYTORCH_NPU_ALLOC_CONF: "expandable_segments:True"
    VLLM_ASCEND_BALANCE_SCHEDULING: "1"
    LD_LIBRARY_PATH: "/usr/local/lib:$LD_LIBRARY_PATH"
    PYTHONHASHSEED: "0"
    ASCEND_BUFFER_POOL: "2:4"
    ACL_OP_INIT_MODE: "1"
    LMCACHE_CONFIG_FILE: __LMCACHE_CONFIG_FILE__
  health_url: http://127.0.0.1:8055/v1/models
  startup_timeout: 1800
  stop_timeout: 30

benchmark:
  kind: multi-round-qa
  command:
    - python3
    - /workspace/lmcaches-daily/LMCache/benchmarks/multi_round_qa/multi-round-qa.py
  num_users: 100
  num_rounds: 20
  qps: 0.5
  shared_system_prompt: 1000
  user_history_prompt: 500
  answer_len: 500
  model: Qwen3-32B
  base_url: http://127.0.0.1:8055/v1
  time: 3600
  log_interval: 30
  extra_args: []
  source_repository: /workspace/lmcaches-daily/LMCache-Ascend

serve:
  schedule: "02:00"
  source_branch: main
  web_host: 0.0.0.0
  web_port: 8999
  uninstall_command:
    - pip
    - uninstall
    - -y
    - lmcache-ascend
  install_command:
    - pip
    - install
    - -v
    - --no-build-isolation
    - -e
    - .
"""


class ConfigError(ValueError):
    """A user-correctable configuration problem."""


@dataclass(frozen=True)
class VLLMConfig:
    command: tuple[str, ...]
    env: dict[str, str]
    health_url: str
    startup_timeout: float
    stop_timeout: float


@dataclass(frozen=True)
class BenchmarkConfig:
    kind: str
    command: tuple[str, ...]
    num_users: int
    num_rounds: int
    qps: float
    shared_system_prompt: int
    user_history_prompt: int
    answer_len: int
    model: str
    base_url: str
    time: int | None
    log_interval: int
    extra_args: tuple[str, ...]
    source_repository: Path | None = None


@dataclass(frozen=True)
class ServeConfig:
    schedule: str = "02:00"
    source_branch: str = "main"
    web_host: str = "0.0.0.0"
    web_port: int = 8999
    uninstall_command: tuple[str, ...] = (
        "pip",
        "uninstall",
        "-y",
        "lmcache-ascend",
    )
    install_command: tuple[str, ...] = (
        "pip",
        "install",
        "-v",
        "--no-build-isolation",
        "-e",
        ".",
    )


@dataclass(frozen=True)
class Config:
    path: Path
    home: Path
    vllm: VLLMConfig
    benchmark: BenchmarkConfig
    serve: ServeConfig = field(default_factory=ServeConfig)


def initialize_home(home: Path | None = None) -> Path:
    """Create the runtime layout and write the example configuration."""
    root = ensure_home(home)
    path = root / "config.yaml"
    if path.exists():
        raise ConfigError(f"configuration already exists: {path}")
    lmcache_directory = root / "lmcache-ascend_configs"
    lmcache_directory.mkdir(exist_ok=True)
    lmcache_config_path = lmcache_directory / "lmca_config.yaml"
    if not lmcache_config_path.exists():
        lmcache_config_path.write_text(DEFAULT_LMCACHE_CONFIG, encoding="utf-8")
    config_text = DEFAULT_CONFIG.replace(
        "__LMCACHE_CONFIG_FILE__", json.dumps(str(lmcache_config_path.resolve()))
    )
    path.write_text(config_text, encoding="utf-8")
    return path


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a YAML mapping")
    return value


def _required(mapping: dict[str, Any], key: str, section: str) -> Any:
    if key not in mapping:
        raise ConfigError(f"missing required setting: {section}.{key}")
    return mapping[key]


def _command(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{name} must be a non-empty YAML list")
    if not all(isinstance(item, (str, int, float)) for item in value):
        raise ConfigError(f"{name} may contain only strings and numbers")
    return tuple(str(item) for item in value)


def _expand_environment(values: Any) -> dict[str, str]:
    mapping = _mapping(values or {}, "vllm.env")
    expanded: dict[str, str] = {}
    environment = dict(os.environ)
    variable = re.compile(
        r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))"
    )
    for key, value in mapping.items():
        if not isinstance(key, str) or not isinstance(value, (str, int, float, bool)):
            raise ConfigError("vllm.env keys and values must be scalar values")
        available = {**environment, **expanded}
        expanded[key] = variable.sub(
            lambda match, values=available: values.get(
                match.group(1) or match.group(2), ""
            ),
            str(value),
        )
    return expanded


def _positive_float(value: Any, name: str) -> float:
    try:
        converted = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a positive number") from exc
    if not isfinite(converted) or converted <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return converted


def _positive_int(value: Any, name: str) -> int:
    try:
        converted = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a positive integer") from exc
    if converted <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return converted


def _non_negative_int(value: Any, name: str) -> int:
    try:
        converted = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a non-negative integer") from exc
    if converted < 0:
        raise ConfigError(f"{name} must be zero or greater")
    return converted


def _port(value: Any, name: str) -> int:
    try:
        converted = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be an integer from 1 through 65535") from exc
    if not 1 <= converted <= 65535:
        raise ConfigError(f"{name} must be an integer from 1 through 65535")
    return converted


def _host(value: Any, name: str) -> str:
    text = str(value).strip()
    if not text or any(character.isspace() for character in text):
        raise ConfigError(f"{name} must be a non-empty host name or address")
    return text


def _http_url(value: Any, name: str) -> str:
    text = str(value)
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigError(f"{name} must be an absolute http:// or https:// URL")
    return text


def _schedule(value: Any) -> str:
    text = str(value)
    try:
        hour_text, minute_text = text.split(":", 1)
        parsed = wall_time(hour=int(hour_text), minute=int(minute_text))
    except (TypeError, ValueError) as exc:
        raise ConfigError("serve.schedule must use 24-hour HH:MM format") from exc
    if text != parsed.strftime("%H:%M"):
        raise ConfigError("serve.schedule must use 24-hour HH:MM format")
    return text


def load_config(path: Path | None = None) -> Config:
    """Load and validate a single lmcat YAML configuration."""
    config_path = (path or get_home() / "config.yaml").expanduser().resolve()
    if not config_path.is_file():
        raise ConfigError(
            f"configuration does not exist: {config_path}; run lmcat init"
        )
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {config_path}: {exc}") from exc
    root = _mapping(raw, "configuration")
    vllm_raw = _mapping(_required(root, "vllm", "configuration"), "vllm")
    benchmark_raw = _mapping(_required(root, "benchmark", "configuration"), "benchmark")
    serve_raw = _mapping(root.get("serve", {}), "serve")

    vllm = VLLMConfig(
        command=_command(_required(vllm_raw, "command", "vllm"), "vllm.command"),
        env=_expand_environment(vllm_raw.get("env", {})),
        health_url=_http_url(
            _required(vllm_raw, "health_url", "vllm"), "vllm.health_url"
        ),
        startup_timeout=_positive_float(
            vllm_raw.get("startup_timeout", 1800), "vllm.startup_timeout"
        ),
        stop_timeout=_positive_float(
            vllm_raw.get("stop_timeout", 30), "vllm.stop_timeout"
        ),
    )
    benchmark = BenchmarkConfig(
        kind=str(_required(benchmark_raw, "kind", "benchmark")),
        command=_command(
            _required(benchmark_raw, "command", "benchmark"), "benchmark.command"
        ),
        num_users=_positive_int(
            _required(benchmark_raw, "num_users", "benchmark"),
            "benchmark.num_users",
        ),
        num_rounds=_positive_int(
            _required(benchmark_raw, "num_rounds", "benchmark"),
            "benchmark.num_rounds",
        ),
        qps=_positive_float(
            _required(benchmark_raw, "qps", "benchmark"), "benchmark.qps"
        ),
        shared_system_prompt=_non_negative_int(
            _required(benchmark_raw, "shared_system_prompt", "benchmark"),
            "benchmark.shared_system_prompt",
        ),
        user_history_prompt=_non_negative_int(
            _required(benchmark_raw, "user_history_prompt", "benchmark"),
            "benchmark.user_history_prompt",
        ),
        answer_len=_positive_int(
            _required(benchmark_raw, "answer_len", "benchmark"),
            "benchmark.answer_len",
        ),
        model=str(_required(benchmark_raw, "model", "benchmark")),
        base_url=_http_url(
            _required(benchmark_raw, "base_url", "benchmark"),
            "benchmark.base_url",
        ),
        time=(
            _positive_int(benchmark_raw["time"], "benchmark.time")
            if benchmark_raw.get("time") is not None
            else None
        ),
        log_interval=_positive_int(
            benchmark_raw.get("log_interval", 30), "benchmark.log_interval"
        ),
        extra_args=_command(benchmark_raw.get("extra_args", []), "benchmark.extra_args")
        if benchmark_raw.get("extra_args")
        else (),
        source_repository=(
            Path(str(benchmark_raw["source_repository"])).expanduser()
            if benchmark_raw.get("source_repository")
            else None
        ),
    )
    serve = ServeConfig(
        schedule=_schedule(serve_raw.get("schedule", "02:00")),
        source_branch=str(serve_raw.get("source_branch", "main")),
        web_host=_host(serve_raw.get("web_host", "0.0.0.0"), "serve.web_host"),
        web_port=_port(serve_raw.get("web_port", 8999), "serve.web_port"),
        uninstall_command=_command(
            serve_raw.get(
                "uninstall_command",
                ["pip", "uninstall", "-y", "lmcache-ascend"],
            ),
            "serve.uninstall_command",
        ),
        install_command=_command(
            serve_raw.get(
                "install_command",
                [
                    "pip",
                    "install",
                    "-v",
                    "--no-build-isolation",
                    "-e",
                    ".",
                ],
            ),
            "serve.install_command",
        ),
    )
    return Config(
        path=config_path,
        home=config_path.parent,
        vllm=vllm,
        benchmark=benchmark,
        serve=serve,
    )
