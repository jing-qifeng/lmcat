from __future__ import annotations

from pathlib import Path

import pytest

from lmcat.execenv import (
    ExecEnvError,
    add_exec_env,
    list_exec_envs,
    local_exec_env,
    parse_exec_env,
    remove_exec_env,
    resolve_exec_env,
    show_exec_env,
)
from lmcat.ops import execution_operations


def test_parse_host_and_container():
    host = parse_exec_env("root@115.120.47.8", alias="hwb8", note="npu")
    container = parse_exec_env("root@115.120.47.8:abc123def")

    assert host.kind == "host"
    assert host.ref == "root@115.120.47.8"
    assert host.alias == "hwb8"
    assert container.kind == "container"
    assert container.container == "abc123def"
    assert container.ref == "root@115.120.47.8:abc123def"


@pytest.mark.parametrize(
    "spec",
    [
        "local",
        "root@",
        "@10.0.0.1",
        "root@10.0.0.1:",
        "root@999.1.1.1",
        "no-at-sign",
        "root@10.0.0.1:has space",
    ],
)
def test_parse_rejects_malformed_specs(spec: str):
    with pytest.raises(ExecEnvError):
        parse_exec_env(spec)


def test_catalog_round_trip_and_alias_lookup(tmp_path: Path):
    added = add_exec_env(
        tmp_path, "root@115.120.47.8:lmcache", alias="hwb8", ssh_port=2222
    )

    listed = list_exec_envs(tmp_path)

    assert listed[0].ref == "local"
    assert added.ref in {item.ref for item in listed}
    assert show_exec_env(tmp_path, "hwb8").ssh_port == 2222
    assert resolve_exec_env(tmp_path, None).kind == "local"
    assert resolve_exec_env(tmp_path, "local").ref == "local"
    assert resolve_exec_env(tmp_path, "hwb8").ref == added.ref


def test_duplicate_ref_and_alias_are_rejected(tmp_path: Path):
    add_exec_env(tmp_path, "root@10.0.0.2", alias="hwb")

    with pytest.raises(ExecEnvError, match="already exists"):
        add_exec_env(tmp_path, "root@10.0.0.2")
    with pytest.raises(ExecEnvError, match="alias already exists"):
        add_exec_env(tmp_path, "root@10.0.0.3", alias="hwb")


def test_local_cannot_be_removed_and_unknown_ref_fails(tmp_path: Path):
    with pytest.raises(ExecEnvError, match="cannot be removed"):
        remove_exec_env(tmp_path, "local")
    with pytest.raises(ExecEnvError, match="unknown execution environment"):
        show_exec_env(tmp_path, "root@10.0.0.9")


def test_remove_by_alias(tmp_path: Path):
    add_exec_env(tmp_path, "root@10.0.0.4", alias="hwb4")

    removed = remove_exec_env(tmp_path, "hwb4")

    assert removed.ref == "root@10.0.0.4"
    assert [item.ref for item in list_exec_envs(tmp_path)] == ["local"]


def test_local_environment_is_stable():
    env = local_exec_env()

    assert env.kind == "local"
    assert env.ref == "local"
    assert env.enabled


def test_execution_operation_list_is_stable():
    names = [item.name for item in execution_operations()]

    assert names == [
        "exec_env.list",
        "exec_env.show",
        "exec_env.add",
        "exec_env.remove",
        "exec_env.probe",
        "exec_env.resolve",
        "case.list",
        "case.show",
        "case.default",
        "case.unset",
        "case.import",
        "case.remove",
        "test.start",
        "test.stop",
        "test.status",
        "test.logs",
    ]
    assert len(names) == len(set(names))
