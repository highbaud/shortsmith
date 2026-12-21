"""build_sfx_pack: each ffmpeg call gets the clip deadline, and a timeout fails the sound."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import build_sfx_pack
from shortsmith._process import CLIP_TIMEOUT_S


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    monkeypatch.setattr(build_sfx_pack, "resolve_executable", lambda name: name)
    return []


def test_peak_and_convert_pass_the_clip_deadline(
    seen: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def run(cmd, **kwargs):
        seen.append(kwargs)
        if "volumedetect" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stderr="max_volume: -3.0 dB")
        Path(cmd[-1]).write_bytes(b"out")
        return subprocess.CompletedProcess(cmd, 0, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    src = tmp_path / "in.wav"
    src.write_bytes(b"in")

    assert build_sfx_pack.normalize_one(src, tmp_path / "out.wav") is True
    assert [k["timeout"] for k in seen] == [CLIP_TIMEOUT_S, CLIP_TIMEOUT_S]


@pytest.mark.parametrize("hung_step", ["volumedetect", "convert"])
def test_timeout_fails_the_sound(
    seen: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, hung_step: str
) -> None:
    def run(cmd, **kwargs):
        step = "volumedetect" if "volumedetect" in cmd else "convert"
        if step == hung_step:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, 0, stderr="max_volume: -3.0 dB")

    monkeypatch.setattr(subprocess, "run", run)
    src = tmp_path / "in.wav"
    src.write_bytes(b"in")
    dst = tmp_path / "out.wav"

    assert build_sfx_pack.normalize_one(src, dst) is False
    assert not dst.exists()
