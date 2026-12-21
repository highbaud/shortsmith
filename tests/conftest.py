"""Shared test setup."""

from __future__ import annotations

import subprocess

import pytest

from shortsmith import _process


@pytest.fixture(autouse=True)
def tree_commands_use_the_subprocess_run_seam(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let one fake of subprocess.run cover every external command.

    In production, a tool that starts its own children (npx, uv, grok) runs through
    _process.run_tree, which uses Popen so it can stop the whole process tree. Tests
    fake commands at subprocess.run, so here tree commands go through it as well.
    tests/test_process_run_command.py tests the real run_tree.
    """
    monkeypatch.setattr(
        _process, "run_tree", lambda command, **kwargs: subprocess.run(command, **kwargs)
    )
