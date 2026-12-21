"""Every external command has a deadline, with two documented exceptions."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_CALLS = {"run", "call", "check_call", "check_output"}

# (file, function) -> why that subprocess call has no deadline. Only remove entries.
NO_DEADLINE = {
    ("shortsmith/rendering/batch.py", "_run_pipeline"): (
        "runs the whole pipeline; every command inside it has its own deadline"
    ),
    ("shortsmith/rendering/source_discovery.py", "_grok_hidden"): (
        "hidden launcher; the worker it starts is bounded by the Grok deadline"
    ),
}


def _source_files() -> list[Path]:
    files = [*(ROOT / "shortsmith").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]
    for project in ("whisperx-align", "audio-enhance"):
        files += (ROOT / project).glob("*.py")
    return sorted(files)


def _subprocess_calls(tree: ast.Module) -> Iterator[tuple[str, ast.AST, ast.Call]]:
    """(enclosing function name, enclosing function node, call) for subprocess.<name>(...)."""
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
            ):
                yield function.name, function, node


def _has_timeout(call: ast.Call) -> bool:
    return any(keyword.arg == "timeout" for keyword in call.keywords)


def _waits_with_timeout(function: ast.AST) -> bool:
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "communicate"
        and _has_timeout(node)
        for node in ast.walk(function)
    )


def _unbounded_calls() -> set[tuple[str, str]]:
    unbounded = set()
    for path in _source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, function, call in _subprocess_calls(tree):
            kind = call.func.attr  # type: ignore[attr-defined]
            bounded = (
                _has_timeout(call)
                if kind in RUN_CALLS
                else _waits_with_timeout(function)
                if kind == "Popen"
                else True
            )
            if not bounded:
                unbounded.add((path.relative_to(ROOT).as_posix(), name))
    return unbounded


def test_every_external_command_has_a_deadline() -> None:
    assert _unbounded_calls() - set(NO_DEADLINE) == set()


def test_the_exception_list_has_no_stale_entries() -> None:
    assert set(NO_DEADLINE) - _unbounded_calls() == set()
