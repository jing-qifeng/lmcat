from pathlib import Path

import pytest

from lmcat.config import ConfigError, initialize_home, load_config
from lmcat.paths import get_home


def test_home_prefers_lmcat_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("LMCAT_HOME", str(tmp_path))

    assert get_home() == tmp_path


def test_home_defaults_below_user_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("LMCAT_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert get_home() == tmp_path / ".lmcat"


def test_init_and_load_default_config(tmp_path: Path):
    path = initialize_home(tmp_path)

    config = load_config(path)

    assert path == tmp_path / "config.yaml"
    assert config.vllm.command[:2] == ("vllm", "serve")
    assert config.benchmark.kind == "multi-round-qa"
    assert config.benchmark.time == 3600
    assert config.serve.schedule == "02:00"
    assert config.serve.source_branch == "main"
    assert config.web.host == "0.0.0.0"
    assert config.web.port == 8999
    assert config.serve.uninstall_command == (
        "pip",
        "uninstall",
        "-y",
        "lmcache-ascend",
    )
    assert config.serve.install_command == (
        "pip",
        "install",
        "-v",
        "--no-build-isolation",
        "-e",
        ".",
    )
    assert (tmp_path / "logs").is_dir()
    assert (tmp_path / "run").is_dir()
    assert (tmp_path / "artifacts").is_dir()


def test_init_writes_default_lmcache_ascend_config(tmp_path: Path):
    initialize_home(tmp_path)

    lmcache_config = tmp_path / "lmcache-ascend_configs" / "lmca_config.yaml"

    assert lmcache_config.read_text(encoding="utf-8") == (
        "max_local_cpu_size: 100\n"
        "enable_blending: False\n"
        "local_cpu: true\n"
        "chunk_size: 256\n"
    )


def test_default_vllm_environment_uses_initialized_lmcache_config(tmp_path: Path):
    config = load_config(initialize_home(tmp_path))

    assert config.vllm.env["LMCACHE_CONFIG_FILE"] == str(
        tmp_path / "lmcache-ascend_configs" / "lmca_config.yaml"
    )


def test_initialize_refuses_to_overwrite_existing_config(tmp_path: Path):
    path = initialize_home(tmp_path)

    with pytest.raises(ConfigError, match="already exists"):
        initialize_home(tmp_path)

    assert path.exists()


def test_load_reports_missing_required_section(tmp_path: Path):
    config_path = tmp_path / "broken.yaml"
    config_path.write_text("vllm: {}\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="benchmark"):
        load_config(config_path)


def test_environment_values_expand_against_process_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/existing")
    path = initialize_home(tmp_path)

    config = load_config(path)

    assert config.vllm.env["LD_LIBRARY_PATH"] == "/usr/local/lib:/existing"


def test_environment_expansion_matches_whole_variable_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("FOO", "alpha")
    monkeypatch.setenv("FOO_BAR", "beta")
    path = initialize_home(tmp_path)
    text = path.read_text(encoding="utf-8").replace(
        "HCCL_OP_EXPANSION_MODE: AIV",
        'HCCL_OP_EXPANSION_MODE: "$FOO_BAR/$FOO/${FOO_BAR}"',
    )
    path.write_text(text, encoding="utf-8")

    config = load_config(path)

    assert config.vllm.env["HCCL_OP_EXPANSION_MODE"] == "beta/alpha/beta"


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("startup_timeout: 1800", "startup_timeout: nope", "startup_timeout"),
        ("startup_timeout: 1800", "startup_timeout: .inf", "startup_timeout"),
        ("stop_timeout: 30", "stop_timeout: 0", "stop_timeout"),
        ("qps: 0.5", "qps: -1", "qps"),
        ("qps: 0.5", "qps: .nan", "qps"),
        (
            "health_url: http://127.0.0.1:8055/v1/models",
            "health_url: not-a-url",
            "health_url",
        ),
    ],
)
def test_invalid_values_are_reported_as_config_errors(
    tmp_path: Path, old: str, new: str, message: str
):
    path = initialize_home(tmp_path)
    path.write_text(
        path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8"
    )

    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_default_model_matches_served_model_name(tmp_path: Path):
    config = load_config(initialize_home(tmp_path))
    flag_index = config.vllm.command.index("--served-model-name")

    assert config.benchmark.model == config.vllm.command[flag_index + 1]


def test_default_vllm_command_enables_lmcache_connector(tmp_path: Path):
    config = load_config(initialize_home(tmp_path))
    flag_index = config.vllm.command.index("--kv-transfer-config")

    assert config.vllm.command[flag_index + 1] == (
        '{"kv_connector":"LMCacheAscendConnector","kv_role":"kv_both"}'
    )


def test_default_config_identifies_source_repository(tmp_path: Path):
    config = load_config(initialize_home(tmp_path))

    assert config.benchmark.source_repository == Path(
        "/workspace/lmcaches-daily/LMCache-Ascend"
    )


def test_invalid_serve_schedule_is_rejected(tmp_path: Path):
    path = initialize_home(tmp_path)
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            'schedule: "02:00"', 'schedule: "25:00"'
        ),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="serve.schedule"):
        load_config(path)


@pytest.mark.parametrize("port", (0, 65536, "not-a-port"))
def test_invalid_web_port_is_rejected(tmp_path: Path, port: object):
    path = initialize_home(tmp_path)
    path.write_text(
        path.read_text(encoding="utf-8").replace("  port: 8999", f"  port: {port}"),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="web.port"):
        load_config(path)


def test_web_settings_default_when_missing_from_existing_config(tmp_path: Path):
    path = initialize_home(tmp_path)
    path.write_text(
        path.read_text(encoding="utf-8")
        .replace("  host: 0.0.0.0\n", "")
        .replace("  port: 8999\n", ""),
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.web.host == "0.0.0.0"
    assert config.web.port == 8999


def test_legacy_serve_web_settings_still_apply(tmp_path: Path):
    path = initialize_home(tmp_path)
    text = path.read_text(encoding="utf-8")
    text = text.replace("web:\n  host: 0.0.0.0\n  port: 8999\n\n", "")
    text = text.replace(
        "  source_branch: main\n",
        "  source_branch: main\n  web_host: 127.0.0.1\n  web_port: 18080\n",
    )
    path.write_text(text, encoding="utf-8")

    config = load_config(path)

    assert config.web.host == "127.0.0.1"
    assert config.web.port == 18080


def test_init_writes_default_web_settings(tmp_path: Path):
    path = initialize_home(tmp_path)

    config_text = path.read_text(encoding="utf-8")

    assert "web:\n  host: 0.0.0.0\n  port: 8999\n" in config_text
