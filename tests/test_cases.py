from __future__ import annotations

from pathlib import Path

import pytest

from lmcat.cases import (
    CaseError,
    apply_case,
    get_default_name,
    import_case,
    list_cases,
    remove_case,
    resolve_case,
    set_default_case,
    unset_default_case,
)
from lmcat.config import initialize_home, load_config

SHORT_CASE = """\
name: short-qa
kind: multi-round-qa
description: A short parameter set.
command:
  - python3
  - /tmp/multi-round-qa.py
num_users: 4
num_rounds: 2
qps: 1
shared_system_prompt: 0
user_history_prompt: 0
answer_len: 8
model: Qwen3-32B
base_url: http://127.0.0.1:8055/v1
time: 30
"""


def test_builtin_case_is_visible_before_init(tmp_path: Path):
    cases = list_cases(tmp_path)

    assert [case.name for case in cases] == ["multi-round-qa"]
    assert cases[0].origin == "builtin"
    assert cases[0].benchmark.kind == "multi-round-qa"
    assert get_default_name(tmp_path) is None


def test_init_seeds_a_user_copy_and_selects_it(tmp_path: Path):
    initialize_home(tmp_path)

    cases = list_cases(tmp_path)

    assert cases[0].name == "multi-round-qa"
    assert cases[0].origin == "user"
    assert get_default_name(tmp_path) == "multi-round-qa"
    assert (tmp_path / "cases" / "multi-round-qa.yaml").is_file()


def test_import_select_and_remove_a_user_case(tmp_path: Path):
    source = tmp_path / "incoming" / "short-qa.yaml"
    source.parent.mkdir()
    source.write_text(SHORT_CASE, encoding="utf-8")

    imported = import_case(tmp_path, source)
    set_default_case(tmp_path, "short-qa")
    selected = resolve_case(tmp_path, None)

    assert imported.origin == "user"
    assert imported.benchmark.num_users == 4
    assert selected is not None
    assert selected.name == "short-qa"
    assert [case.name for case in list_cases(tmp_path)] == [
        "short-qa",
        "multi-round-qa",
    ]

    message = remove_case(tmp_path, "short-qa")

    assert "cleared the default" in message
    assert get_default_name(tmp_path) is None
    assert resolve_case(tmp_path, None) is None


def test_user_file_hides_the_builtin_case(tmp_path: Path):
    initialize_home(tmp_path)
    path = tmp_path / "cases" / "multi-round-qa.yaml"
    text = path.read_text(encoding="utf-8").replace("num_users: 100", "num_users: 7")
    path.write_text(text, encoding="utf-8")

    case = resolve_case(tmp_path, "multi-round-qa")
    config = apply_case(load_config(tmp_path / "config.yaml"), case)

    assert case is not None
    assert case.origin == "user"
    assert config.benchmark.num_users == 7
    assert config.benchmark.kind == "multi-round-qa"


def test_removing_a_user_copy_restores_the_builtin(tmp_path: Path):
    initialize_home(tmp_path)

    message = remove_case(tmp_path, "multi-round-qa")

    assert "built-in case remains" in message
    assert list_cases(tmp_path)[0].origin == "builtin"
    assert get_default_name(tmp_path) == "multi-round-qa"


def test_builtin_case_cannot_be_removed(tmp_path: Path):
    with pytest.raises(CaseError, match="built in"):
        remove_case(tmp_path, "multi-round-qa")


def test_unknown_case_and_bad_yaml_are_rejected(tmp_path: Path):
    with pytest.raises(CaseError, match="unknown benchmark case"):
        set_default_case(tmp_path, "missing")

    broken = tmp_path / "broken.yaml"
    broken.write_text("name: broken\nkind: multi-round-qa\n", encoding="utf-8")
    with pytest.raises(CaseError, match="missing required setting"):
        import_case(tmp_path, broken)

    unset_default_case(tmp_path)
    assert get_default_name(tmp_path) is None


def test_case_name_must_match_the_filename(tmp_path: Path):
    path = tmp_path / "short-qa.yaml"
    path.write_text(
        SHORT_CASE.replace("name: short-qa", "name: other"),
        encoding="utf-8",
    )

    with pytest.raises(CaseError, match="declares name"):
        import_case(tmp_path, path)
