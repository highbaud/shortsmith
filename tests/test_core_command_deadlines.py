"""Each pipeline-core external command passes its approved deadline."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from shortsmith import _media, clean_clips, cut_clips, enhance_audio, normalize, sfx, word_pauses
from shortsmith._process import CLIP_TIMEOUT_S, SOURCE_TIMEOUT_S, TIMED_OUT_RETURNCODE
from shortsmith.config import Config


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    timeouts: list[float] = []

    def fake(command, **kwargs):
        timeouts.append(kwargs["timeout"])
        stdout = "1.5" if kwargs.get("text") else b""
        return subprocess.CompletedProcess(command, 0, stdout, "" if kwargs.get("text") else b"")

    monkeypatch.setattr(subprocess, "run", fake)
    for module in (_media, clean_clips, cut_clips, enhance_audio, normalize, sfx, word_pauses):
        monkeypatch.setattr(module, "resolve_executable", lambda name: name)
    return timeouts


def test_probe_duration_uses_clip_deadline(seen: list[float]) -> None:
    _media.probe_duration(Path("a.mp4"))
    assert seen == [CLIP_TIMEOUT_S]


def test_clean_clips_ffmpeg_uses_clip_deadline(seen: list[float]) -> None:
    clean_clips._apply_cuts_ffmpeg(Path("a.mp4"), [], Path("o.mp4"))
    clean_clips._apply_cuts_ffmpeg(Path("a.mp4"), [(1.0, 2.0)], Path("o.mp4"))
    assert seen == [CLIP_TIMEOUT_S, CLIP_TIMEOUT_S]


def test_cut_clips_deadlines(seen: list[float], tmp_path: Path) -> None:
    cut_clips._ffmpeg_cut_segments(Path("src.mp4"), [(0.0, 5.0)], tmp_path, 1)
    assert seen == [SOURCE_TIMEOUT_S]
    seen.clear()
    cut_clips._ffmpeg_concat_with_xfade([Path("a.mp4")], Path("o.mp4"), 0.1)
    cut_clips._ffmpeg_concat_with_xfade(
        [Path("a.mp4"), Path("b.mp4")], Path("o.mp4"), 0.1, durations=[3.0, 3.0])
    assert seen == [CLIP_TIMEOUT_S, CLIP_TIMEOUT_S]


def test_enhance_audio_deadlines(seen: list[float], tmp_path: Path) -> None:
    job = enhance_audio._EnhancementJob(
        {"rank": 1}, tmp_path / "c.mp4", tmp_path / "s.wav", tmp_path / "e.wav", tmp_path / "o.mp4")
    enhance_audio._extract_source(job)
    enhance_audio._mux_enhanced(job)
    assert seen == [CLIP_TIMEOUT_S, CLIP_TIMEOUT_S]
    seen.clear()
    (tmp_path / "s.wav").write_bytes(b"x")
    for runner in (enhance_audio._run_resemble, enhance_audio._run_deepfilter):
        with pytest.raises(RuntimeError):  # the fake tool writes no output file
            runner(tmp_path / "s.wav", tmp_path / "out.wav")
    assert seen == [CLIP_TIMEOUT_S, CLIP_TIMEOUT_S]


def test_loudnorm_deadline_and_timeout_takes_failure_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[float] = []

    def fake(command, **kwargs):
        calls.append(kwargs["timeout"])
        return subprocess.CompletedProcess(command, TIMED_OUT_RETURNCODE, "", "timed out")

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(normalize, "resolve_executable", lambda name: name)
    src, out = tmp_path / "in.wav", tmp_path / "out.wav"
    src.write_bytes(b"x")
    assert normalize.loudnorm_two_pass(src, out, Config()) is False
    assert calls == [CLIP_TIMEOUT_S]
    assert out.read_bytes() == b"x"


def test_word_pauses_uses_source_deadline_and_timeout_is_unmeasured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[float] = []

    def fake(command, **kwargs):
        calls.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(word_pauses, "resolve_executable", lambda name: name)
    assert word_pauses.measure_levels(Path("a.mp4")) is None
    assert calls == [SOURCE_TIMEOUT_S]


def test_sfx_deadlines(seen: list[float], tmp_path: Path) -> None:
    final = tmp_path / "f.mp4"
    assert sfx.apply_sfx(final, [], {}, tmp_path / "o.mp4", Config()) is None
    event = sfx.SfxEvent(t=1.0, slot="whoosh", gain=1.0)
    sfx_file = tmp_path / "w.wav"
    assert sfx.apply_sfx(final, [event], {"whoosh": [sfx_file]}, tmp_path / "o.mp4", Config()) is None
    assert sfx.apply_sfx(final, [event], {}, tmp_path / "o.mp4", Config()) is None
    assert seen == [CLIP_TIMEOUT_S] * 3
