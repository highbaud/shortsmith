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
        "runs the whole pipeline; each external command inside it has its own deadline"
    ),
    ("shortsmith/rendering/source_discovery.py", "_grok_hidden"): (
        "hidden launcher; the worker it starts is bounded by the Grok deadline"
    ),
}


# Tools that start their own child processes: a timeout must stop the whole tree.
TREE_COMMANDS = {
    ("shortsmith/align.py", "_run_whisperx_batch"),
    ("shortsmith/enhance_audio.py", "_run_clearvoice_batch"),
    ("shortsmith/rendering/hyperframes.py", "render_project"),
    ("shortsmith/rendering/render_remotion/__init__.py", "_run_remotion"),
    ("shortsmith/rendering/source_capture.py", "capture_page"),
    ("shortsmith/rendering/source_discovery.py", "_grok_process"),
    ("scripts/smoke_test.py", "main"),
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


def _functions() -> Iterator[tuple[str, ast.Module, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for path in _source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                yield path.relative_to(ROOT).as_posix(), tree, node


def _run_command_calls(function: ast.AST) -> Iterator[ast.Call]:
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "run_command":
            yield node


_ABSENT = object()


def _argument(call: ast.Call, name: str) -> object:
    """The keyword's literal value, the AST node of a non-literal, or _ABSENT."""
    for keyword in call.keywords:
        if keyword.arg == name:
            value = keyword.value
            return value.value if isinstance(value, ast.Constant) else value
    return _ABSENT


def test_no_command_starts_outside_the_checked_calls() -> None:
    """The checks here read `subprocess.<name>(...)` and `run_command(...)` inside functions."""
    escapes = []
    for path in _source_files():
        name = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                escapes.append((name, "from subprocess import"))
            if isinstance(node, ast.Import) and any(
                alias.name == "subprocess" and alias.asname for alias in node.names
            ):
                escapes.append((name, "import subprocess as"))
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and (node.func.value.id, node.func.attr)
                in {("os", "system"), ("os", "popen"), ("asyncio", "create_subprocess_exec")}
            ):
                escapes.append((name, f"{node.func.value.id}.{node.func.attr}"))
        for statement in tree.body:  # module level: outside every function
            if not isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                for node in ast.walk(statement):
                    if (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "subprocess"
                    ):
                        escapes.append((name, "module-level subprocess call"))
    assert escapes == []


def test_run_command_always_gets_a_real_deadline() -> None:
    missing = [
        (name, function.name)
        for name, _tree, function in _functions()
        for call in _run_command_calls(function)
        if _argument(call, "timeout") in (_ABSENT, None)
    ]
    assert missing == []


def test_tools_that_start_children_use_tree_mode() -> None:
    with_tree = {
        (name, function.name)
        for name, _tree, function in _functions()
        for call in _run_command_calls(function)
        if _argument(call, "tree") is True
    }
    assert with_tree == TREE_COMMANDS


def test_every_external_command_has_a_deadline() -> None:
    assert _unbounded_calls() - set(NO_DEADLINE) == set()


def test_the_exception_list_has_no_stale_entries() -> None:
    assert set(NO_DEADLINE) - _unbounded_calls() == set()
