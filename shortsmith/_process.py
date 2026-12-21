"""Find and run external tools: explicit Windows lookup, and one deadline policy."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path, PureWindowsPath
from typing import Any

log = logging.getLogger(__name__)

# Deadlines for external commands, in seconds. These are the two limits the batch
# workers already had; the owner approved them for every command (2026-12-21).
CLIP_TIMEOUT_S = 3600  # works on one clip or one short; also the enhance batch
SOURCE_TIMEOUT_S = 7200  # reads a whole source or renders; also the align batch

TIMED_OUT_RETURNCODE = 124  # the exit code timeout(1) reports


def find_windows_path_file(*names: str) -> Path:
    """Find an exact file name in explicit absolute PATH directories only."""
    if not names or any(not name or PureWindowsPath(name).name != name for name in names):
        raise ValueError("Expected tool file names without directory components")
    current = Path.cwd().resolve()
    for entry in os.get_exec_path():
        directory = Path(entry)
        if not directory.is_absolute():
            continue
        directory = directory.resolve()
        if directory == current:
            continue
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate.resolve()
    raise FileNotFoundError("Tool not found in absolute PATH directories: " + ", ".join(names))


def resolve_executable(name: str) -> str:
    """Resolve native Windows tools; keep normal PATH behavior on Unix."""
    if sys.platform != "win32":
        return name
    suffix = PureWindowsPath(name).suffix.lower()
    if suffix and suffix not in {".exe", ".com"}:
        raise ValueError(f"A native Windows executable is required: {name}")
    names = (name,) if suffix else (name + ".exe", name + ".com")
    executable = find_windows_path_file(*names)
    if executable.suffix.lower() not in {".exe", ".com"}:
        raise ValueError(f"A native Windows executable is required: {executable}")
    return str(executable)


def json_events(stdout: str) -> Iterator[dict]:
    """Yield each stdout line that parses as a JSON object; skip the rest."""
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def run_command(
    command: Sequence[str], *, timeout: float, **kwargs: Any
) -> subprocess.CompletedProcess[Any]:
    """Run an external command with a deadline. A timeout counts as a failed command.

    With check=True a timeout raises CalledProcessError; otherwise the result has
    exit code 124. So the failure path each caller already has also covers a hung tool.
    """
    try:
        # check is the caller's choice, passed through in kwargs.
        return subprocess.run(command, timeout=timeout, **kwargs)  # noqa: PLW1510
    except subprocess.TimeoutExpired as exc:
        # shortcut: only the direct child is killed. A tool that starts its own
        # children (npx, uv) can leave them running; use a process group if that shows up.
        log.warning("%s timed out after %g s", Path(str(command[0])).name, timeout)
        text = bool(kwargs.get("text") or kwargs.get("encoding") or kwargs.get("errors"))
        piped = bool(kwargs.get("capture_output"))
        stdout = _captured(exc.stdout, text, piped or kwargs.get("stdout") == subprocess.PIPE)
        stderr = _captured(exc.stderr, text, piped or kwargs.get("stderr") == subprocess.PIPE)
        note = f"\ntimed out after {timeout:g} s"
        if isinstance(stderr, str):
            stderr += note
        elif isinstance(stderr, bytes):
            stderr += note.encode()
        if kwargs.get("check"):
            raise subprocess.CalledProcessError(
                TIMED_OUT_RETURNCODE, exc.cmd, output=stdout, stderr=stderr
            ) from exc
        return subprocess.CompletedProcess(exc.cmd, TIMED_OUT_RETURNCODE, stdout, stderr)


def _captured(data: str | bytes | None, text: bool, piped: bool) -> str | bytes | None:
    """Partial output of a timed-out command, in the type the caller asked for.

    A caller that captures a stream always gets a string or bytes, never None,
    so code that parses the output does not need a special case for a timeout.
    """
    if data is None:
        if not piped:
            return None
        data = ""
    if text and isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    if not text and isinstance(data, str):
        return data.encode("utf-8", errors="replace")
    return data
