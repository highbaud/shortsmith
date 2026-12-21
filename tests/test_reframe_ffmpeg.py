"""ffmpeg encode calls shared by the reframe modes.

`subprocess.run` and `resolve_executable` are faked on the module, so each
test checks the exact argument list that would reach ffmpeg.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from shortsmith._process import CLIP_TIMEOUT_S
from shortsmith.reframe import _ffmpeg

SRC = Path("in.mp4")
OUT = Path("out.mp4")

X264 = ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]
MUX = ["-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart"]
GOP = ["-g", "30", "-keyint_min", "30"]


class _Runner:
    def __init__(self, returncode: int = 0):
        self.returncode = returncode
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        if self.returncode and kwargs.get("check"):
            raise subprocess.CalledProcessError(self.returncode, cmd)
        return subprocess.CompletedProcess(cmd, self.returncode)


@pytest.fixture
def runner(monkeypatch) -> _Runner:
    fake = _Runner()
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(_ffmpeg, "resolve_executable", lambda name: f"/bin/{name}")
    return fake


def test_run_ffmpeg_vf_builds_the_exact_command(runner):
    _ffmpeg.run_ffmpeg_vf(SRC, OUT, "crop=450:800:735:220")
    assert runner.calls == [
        (
            [
                "/bin/ffmpeg",
                "-y",
                "-i",
                "in.mp4",
                "-vf",
                "crop=450:800:735:220",
                *X264,
                *GOP,
                *MUX,
                "out.mp4",
            ],
            {"timeout": CLIP_TIMEOUT_S, "check": True, "capture_output": True},
        )
    ]


def test_run_ffmpeg_filter_complex_maps_one_input_and_the_source_audio(runner):
    _ffmpeg.run_ffmpeg_filter_complex(SRC, OUT, "[0:v]null[outv]")
    assert runner.calls == [
        (
            [
                "/bin/ffmpeg",
                "-y",
                "-i",
                "in.mp4",
                "-filter_complex",
                "[0:v]null[outv]",
                "-map",
                "[outv]",
                "-map",
                "0:a?",
                *X264,
                *GOP,
                *MUX,
                "out.mp4",
            ],
            {"timeout": CLIP_TIMEOUT_S, "check": True, "capture_output": True},
        )
    ]


def test_ffmpeg_center_crop_has_no_gop_pinning(runner):
    _ffmpeg.ffmpeg_center_crop(SRC, OUT)
    assert runner.calls == [
        (
            [
                "/bin/ffmpeg",
                "-y",
                "-i",
                "in.mp4",
                "-vf",
                "crop=ih*9/16:ih,scale=1080:1920:flags=lanczos",
                *X264,
                *MUX,
                "out.mp4",
            ],
            {"timeout": CLIP_TIMEOUT_S, "check": True, "capture_output": True},
        )
    ]


@pytest.mark.parametrize(
    "call",
    [
        lambda: _ffmpeg.run_ffmpeg_vf(SRC, OUT, "crop=1:1:0:0"),
        lambda: _ffmpeg.run_ffmpeg_filter_complex(SRC, OUT, "[0:v]null[outv]"),
        lambda: _ffmpeg.ffmpeg_center_crop(SRC, OUT),
    ],
)
def test_a_failing_ffmpeg_raises_called_process_error(monkeypatch, call):
    monkeypatch.setattr(subprocess, "run", _Runner(returncode=1))
    monkeypatch.setattr(_ffmpeg, "resolve_executable", lambda name: name)
    with pytest.raises(subprocess.CalledProcessError) as exc:
        call()
    assert exc.value.returncode == 1


def test_a_missing_ffmpeg_error_comes_from_resolve_executable(monkeypatch):
    def missing(name):
        raise FileNotFoundError(name)

    monkeypatch.setattr(_ffmpeg, "resolve_executable", missing)
    with pytest.raises(FileNotFoundError, match="ffmpeg"):
        _ffmpeg.ffmpeg_center_crop(SRC, OUT)
