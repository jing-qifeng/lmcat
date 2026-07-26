"""YAML configuration loading and validation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from lmcat.paths import ensure_home, get_home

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
  model: /workspace/models/Qwen3-32B
  base_url: http://127.0.0.1:8055/v1
  time: null
  log_interval: 30
  extra_args: []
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


@dataclass(frozen=True)
class Config:
    path: Path
    home: Path
    vllm: VLLMConfig
    benchmark: BenchmarkConfig


def initialize_home(home: Path | None = None) -> Path:
    """Create the runtime layout and write the example configuration."""
    root = ensure_home(home)
    path = root / "config.yaml"
    if path.exists():
        raise ConfigError(f"configuration already exists: {path}")
    path.write_text(DEFAULT_CONFIG, encoding="utf-8")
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
    for key, value in mapping.items():
        if not isinstance(key, str) or not isinstance(value, (str, int, float, bool)):
            raise ConfigError("vllm.env keys and values must be scalar values")
        text = str(value)
        for env_key, env_value in {**environment, **expanded}.items():
            text = text.replace(f"${env_key}", env_value)
            text = text.replace(f"${{{env_key}}}", env_value)
        expanded[key] = text
    return expanded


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

    vllm = VLLMConfig(
        command=_command(_required(vllm_raw, "command", "vllm"), "vllm.command"),
        env=_expand_environment(vllm_raw.get("env", {})),
        health_url=str(_required(vllm_raw, "health_url", "vllm")),
        startup_timeout=float(vllm_raw.get("startup_timeout", 1800)),
        stop_timeout=float(vllm_raw.get("stop_timeout", 30)),
    )
    benchmark = BenchmarkConfig(
        kind=str(_required(benchmark_raw, "kind", "benchmark")),
        command=_command(
            _required(benchmark_raw, "command", "benchmark"), "benchmark.command"
        ),
        num_users=int(_required(benchmark_raw, "num_users", "benchmark")),
        num_rounds=int(_required(benchmark_raw, "num_rounds", "benchmark")),
        qps=float(_required(benchmark_raw, "qps", "benchmark")),
        shared_system_prompt=int(
            _required(benchmark_raw, "shared_system_prompt", "benchmark")
        ),
        user_history_prompt=int(
            _required(benchmark_raw, "user_history_prompt", "benchmark")
        ),
        answer_len=int(_required(benchmark_raw, "answer_len", "benchmark")),
        model=str(_required(benchmark_raw, "model", "benchmark")),
        base_url=str(_required(benchmark_raw, "base_url", "benchmark")),
        time=(
            int(benchmark_raw["time"])
            if benchmark_raw.get("time") is not None
            else None
        ),
        log_interval=int(benchmark_raw.get("log_interval", 30)),
        extra_args=_command(benchmark_raw.get("extra_args", []), "benchmark.extra_args")
        if benchmark_raw.get("extra_args")
        else (),
    )
    return Config(
        path=config_path,
        home=config_path.parent,
        vllm=vllm,
        benchmark=benchmark,
    )
