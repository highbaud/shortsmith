"""The shared command runner: one deadline policy, and a timeout is a failed command."""

from __future__ import annotations

import logging
import subprocess
import sys
import time

import pytest

from shortsmith import _process
from shortsmith._process import (
    CLIP_TIMEOUT_S,
    SOURCE_TIMEOUT_S,
    TIMED_OUT_RETURNCODE,
    run_command,
)

# tests/conftest.py routes run_tree through subprocess.run; these tests need the real one.
REAL_RUN_TREE = _process.run_tree


def _timing_out(stdout, stderr):
    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"], output=stdout, stderr=stderr)

    return fake_run


def test_the_two_deadlines_are_the_approved_values() -> None:
    assert (CLIP_TIMEOUT_S, SOURCE_TIMEOUT_S, TIMED_OUT_RETURNCODE) == (3600, 7200, 124)


def test_a_finished_command_is_returned_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs, command=command)
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    monkeypatch.setattr(_process.subprocess, "run", fake_run)

    result = run_command(["tool", "-x"], timeout=30, check=True, capture_output=True, text=True)

    assert (result.returncode, result.stdout) == (0, "ok")
    assert seen == {
        "command": ["tool", "-x"],
        "timeout": 30,
        "check": True,
        "capture_output": True,
        "text": True,
    }


def test_a_failed_command_still_raises_its_own_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command, **kwargs):
        raise subprocess.CalledProcessError(3, command, stderr="boom")

    monkeypatch.setattr(_process.subprocess, "run", fake_run)

    with pytest.raises(subprocess.CalledProcessError) as error:
        run_command(["tool"], timeout=30, check=True)

    assert (error.value.returncode, error.value.stderr) == (3, "boom")


def test_timeout_with_check_raises_called_process_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(_process.subprocess, "run", _timing_out("half", "partial"))

    with caplog.at_level(logging.WARNING, logger="shortsmith._process"):
        with pytest.raises(subprocess.CalledProcessError) as error:
            run_command(["C:/bin/ffmpeg.exe", "-i", "x"], timeout=7200, check=True, text=True)

    assert error.value.returncode == 124
    assert error.value.cmd == ["C:/bin/ffmpeg.exe", "-i", "x"]
    assert error.value.stdout == "half"
    assert error.value.stderr == "partial\ntimed out after 7200 s"
    assert isinstance(error.value.__cause__, subprocess.TimeoutExpired)
    assert "ffmpeg.exe timed out after 7200 s" in caplog.text


def test_timeout_without_check_returns_exit_code_124(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_process.subprocess, "run", _timing_out("", ""))

    result = run_command(["ffprobe"], timeout=3600, capture_output=True, encoding="utf-8")

    assert result.returncode == 124
    assert result.stdout == ""
    assert result.stderr == "\ntimed out after 3600 s"


def test_timeout_output_matches_the_mode_the_caller_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # POSIX hands back bytes on a timeout even when the caller asked for text.
    monkeypatch.setattr(_process.subprocess, "run", _timing_out(b"caf\xc3\xa9", b"\xff"))
    as_text = run_command(["tool"], timeout=1, capture_output=True, text=True)
    assert as_text.stdout == "caf\u00e9"
    assert as_text.stderr == "\ufffd\ntimed out after 1 s"

    monkeypatch.setattr(_process.subprocess, "run", _timing_out("abc", "err"))
    as_bytes = run_command(["tool"], timeout=1, capture_output=True)
    assert as_bytes.stdout == b"abc"
    assert as_bytes.stderr == b"err\ntimed out after 1 s"


def test_timeout_without_captured_output_keeps_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_process.subprocess, "run", _timing_out(None, None))

    result = run_command(["tool"], timeout=2)

    assert (result.returncode, result.stdout, result.stderr) == (124, None, None)


def test_timeout_before_any_output_still_gives_a_capturing_caller_strings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # POSIX reports None when the command printed nothing before the deadline.
    monkeypatch.setattr(_process.subprocess, "run", _timing_out(None, None))

    as_text = run_command(["tool"], timeout=2, capture_output=True, text=True)
    assert (as_text.stdout, as_text.stderr) == ("", "\ntimed out after 2 s")

    as_bytes = run_command(["tool"], timeout=2, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert (as_bytes.stdout, as_bytes.stderr) == (b"", b"\ntimed out after 2 s")


def test_a_hung_child_process_is_stopped() -> None:
    started = time.monotonic()

    result = run_command(
        [sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5, capture_output=True
    )

    assert result.returncode == 124
    assert time.monotonic() - started < 30


def test_tree_mode_goes_through_the_tree_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake_tree(command, **kwargs):
        seen.update(kwargs, command=command)
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    def no_plain_run(command, **kwargs):
        raise AssertionError("tree mode must not use subprocess.run")

    monkeypatch.setattr(_process, "run_tree", fake_tree)
    monkeypatch.setattr(_process.subprocess, "run", no_plain_run)

    result = run_command(["npx", "x"], timeout=7200, tree=True, capture_output=True, cwd="k")

    assert result.stdout == "ok"
    assert seen == {"command": ["npx", "x"], "timeout": 7200, "capture_output": True, "cwd": "k"}


def test_tree_mode_timeout_is_also_a_failed_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_process, "run_tree", _timing_out("half", "partial"))

    with pytest.raises(subprocess.CalledProcessError) as error:
        run_command(["npx"], timeout=7200, tree=True, check=True, capture_output=True, text=True)

    assert (error.value.returncode, error.value.stdout) == (124, "half")
    assert error.value.stderr == "partial\ntimed out after 7200 s"


def test_tree_runner_returns_output_and_exit_code() -> None:
    code = "import sys; print('out'); print('err', file=sys.stderr); raise SystemExit(3)"

    result = REAL_RUN_TREE([sys.executable, "-c", code], timeout=60, capture_output=True, text=True)

    assert (result.returncode, result.stdout.strip(), result.stderr.strip()) == (3, "out", "err")


def test_tree_runner_raises_for_a_failed_command_with_check() -> None:
    with pytest.raises(subprocess.CalledProcessError) as error:
        REAL_RUN_TREE([sys.executable, "-c", "raise SystemExit(3)"], timeout=60, check=True)

    assert error.value.returncode == 3


def test_tree_mode_stops_children_that_hold_the_output_pipes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The grandchild inherits the pipes. subprocess.run stops only the parent, and on
    # Windows it then waits for the grandchild, so the call returned after 60 s, not 1 s.
    grandchild = "import time; time.sleep(60)"
    parent = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}]); "
        "print('started', flush=True); time.sleep(60)"
    )
    monkeypatch.setattr(_process, "run_tree", REAL_RUN_TREE)
    started = time.monotonic()

    result = run_command(
        [sys.executable, "-c", parent], timeout=1, tree=True, capture_output=True, text=True
    )

    assert result.returncode == 124
    assert "started" in result.stdout
    assert time.monotonic() - started < 30


def test_tree_runner_passes_stdin_input() -> None:
    code = "import sys; print(sys.stdin.read().upper())"

    result = REAL_RUN_TREE(
        [sys.executable, "-c", code], timeout=60, input="hello", capture_output=True, text=True
    )

    assert (result.returncode, result.stdout.strip()) == (0, "HELLO")
