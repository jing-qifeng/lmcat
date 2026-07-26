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
    assert (tmp_path / "logs").is_dir()
    assert (tmp_path / "run").is_dir()
    assert (tmp_path / "artifacts").is_dir()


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
