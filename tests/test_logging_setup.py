"""Command-line logging has one owner: shortsmith._logging.setup_logging."""
from __future__ import annotations

import ast
import io
import logging
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import click
import pytest

from shortsmith import pipeline
from shortsmith._logging import setup_logging
from shortsmith.rendering import add_sfx, finalize, finalize_exports

ROOT = Path(__file__).resolve().parents[1]

# Entry points whose main() sets up logging. tests/test_script_logging.py checks
# that importing the scripts leaves the root logger alone.
MAIN_ENTRY_POINTS = [
    "scripts/batch_pipeline.py", "scripts/batch_transcribe.py", "scripts/build_sfx_index.py",
    "scripts/build_sfx_pack.py", "scripts/ingest_premade.py", "scripts/redo_existing.py",
    "scripts/redo_outdated.py", "scripts/render_all.py", "scripts/reprocess_all.py",
    "shortsmith/rendering/add_sfx.py", "shortsmith/rendering/finalize.py",
    "shortsmith/rendering/apply_remotion.py", "shortsmith/rendering/gen_broll.py",
    "shortsmith/rendering/render_remotion/__init__.py",
]

LOG_LINE = r"\d\d:\d\d:\d\d \[shortsmith\] INFO: ready\n"


@contextmanager
def bare_root_logger() -> Iterator[logging.Logger]:
    """Root logger with no handlers, restored after. basicConfig does nothing when the
    root logger has handlers, and pytest adds its own while a test body runs."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    root.handlers.clear()
    try:
        yield root
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (getattr(node.func, "attr", None) == name or getattr(node.func, "id", None) == name)
    ]


def test_setup_logging_writes_info_lines_to_stderr_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)

    with bare_root_logger() as root:
        setup_logging()
        logging.getLogger("shortsmith").info("ready")
        logging.getLogger("shortsmith").debug("hidden")
        handler_count, level = len(root.handlers), root.level

    assert (handler_count, level) == (1, logging.INFO)
    assert re.fullmatch(LOG_LINE, stream.getvalue())


def test_setup_logging_writes_to_the_stream_it_is_given() -> None:
    stream = io.StringIO()

    with bare_root_logger():
        setup_logging(stream)
        logging.getLogger("shortsmith").info("ready")

    assert re.fullmatch(LOG_LINE, stream.getvalue())


def test_pipeline_commands_log_to_stdout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)

    with bare_root_logger():
        with pytest.raises(click.ClickException):  # the work dir has no clips.json
            pipeline.story_check_cmd.callback(tmp_path, None)
        logging.getLogger("shortsmith").info("ready")

    assert re.fullmatch(LOG_LINE, stream.getvalue())


def test_only_setup_logging_calls_basic_config() -> None:
    files = [*(ROOT / "shortsmith").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]
    copies = [
        f"{path.relative_to(ROOT).as_posix()}:{call.lineno}"
        for path in sorted(files)
        if path != ROOT / "shortsmith" / "_logging.py"
        for call in _calls(ast.parse(path.read_text(encoding="utf-8")), "basicConfig")
    ]
    assert copies == []


@pytest.mark.parametrize("entry_point", MAIN_ENTRY_POINTS)
def test_entry_point_main_sets_up_logging(entry_point: str) -> None:
    tree = ast.parse((ROOT / entry_point).read_text(encoding="utf-8"))
    (main,) = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main"]
    assert len(_calls(main, "setup_logging")) == 1


@pytest.mark.parametrize("module", [add_sfx, finalize, finalize_exports])
def test_rendering_command_modules_log_under_their_module_name(module: ModuleType) -> None:
    assert module.log.name == module.__name__


# (file, function) -> why it prints. Everything else in shortsmith/rendering logs.
PRINTS = {
    ("shortsmith/rendering/broll_assets.py", "audit_people"): "the audit report is the command's output",
    ("shortsmith/rendering/broll_assets.py", "audit_brands"): "the audit report is the command's output",
    ("shortsmith/rendering/gen_broll.py", "generate"): "the dry-run slide JSON is the command's output",
}


def test_rendering_progress_lines_go_to_loggers_not_print() -> None:
    found: set[tuple[str, str]] = set()
    for path in sorted((ROOT / "shortsmith" / "rendering").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if isinstance(function, ast.FunctionDef) and _calls(function, "print"):
                found.add((path.relative_to(ROOT).as_posix(), function.name))
    assert found == set(PRINTS)
