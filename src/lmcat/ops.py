"""Stable operation list for the lmcat CLI and the future MCP server.

Agents and people call the same functions. The CLI is the interactive front
end; an MCP server can bind :func:`execution_operations` without inventing a
second control plane.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from lmcat.cases import (
    import_case,
    list_cases,
    remove_case,
    set_default_case,
    show_case,
    unset_default_case,
)
from lmcat.execenv import (
    add_exec_env,
    list_exec_envs,
    probe_exec_env,
    remove_exec_env,
    resolve_exec_env,
    show_exec_env,
)
from lmcat.runs import list_tests, read_test_log, start_test, stop_test


@dataclass(frozen=True)
class Operation:
    """One named operation on the execution catalog or a managed test."""

    name: str
    summary: str
    function: Callable[..., Any]


def execution_operations() -> tuple[Operation, ...]:
    """Return the operation list shared by humans and agents."""
    return (
        Operation(
            "exec_env.list",
            "List execution environments, including local.",
            list_exec_envs,
        ),
        Operation(
            "exec_env.show",
            "Show one environment by ref or alias.",
            show_exec_env,
        ),
        Operation(
            "exec_env.add",
            "Register user@host or user@host:container.",
            add_exec_env,
        ),
        Operation(
            "exec_env.remove",
            "Unregister an environment. local cannot be removed.",
            remove_exec_env,
        ),
        Operation(
            "exec_env.probe",
            "Check that an environment can run a command.",
            probe_exec_env,
        ),
        Operation(
            "exec_env.resolve",
            "Resolve a ref, alias, or empty value to an environment.",
            resolve_exec_env,
        ),
        Operation(
            "case.list",
            "List benchmark YAML cases. User files hide built-ins.",
            list_cases,
        ),
        Operation(
            "case.show",
            "Show one benchmark case by name.",
            show_case,
        ),
        Operation(
            "case.default",
            "Select the case used when a run does not name one.",
            set_default_case,
        ),
        Operation(
            "case.unset",
            "Clear the default case so runs use config.yaml.",
            unset_default_case,
        ),
        Operation(
            "case.import",
            "Copy a YAML file into the user case catalog.",
            import_case,
        ),
        Operation(
            "case.remove",
            "Delete a user case. Built-in cases cannot be removed.",
            remove_case,
        ),
        Operation(
            "test.start",
            "Start a managed test on an execution environment.",
            start_test,
        ),
        Operation(
            "test.stop",
            "Stop a managed test and its remote process, if any.",
            stop_test,
        ),
        Operation(
            "test.status",
            "List managed tests and whether their supervisor is alive.",
            list_tests,
        ),
        Operation(
            "test.logs",
            "Read the log of a managed test.",
            read_test_log,
        ),
    )
