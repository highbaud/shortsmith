"""Shot splitting, the two reframe filtergraphs, and ffmpeg failure reasons."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytest

from shortsmith import gallery
from shortsmith._process import CLIP_TIMEOUT_S
from shortsmith.config import Config
from shortsmith.layouts import LayoutSpec
from shortsmith.reframe import _ffmpeg_reason, cut_aware
from shortsmith.reframe.cut_aware import _cut_aware_filtergraph, _shot_boundaries
from shortsmith.reframe.split_stack import _split_stack_filtergraph

# ---------------------------------------------------------------------------
# _shot_boundaries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cuts", "duration", "min_shot", "expected"),
    [
        ([], 10.0, 0.4, [(0.0, 10.0)]),
        ([3.0, 6.0], 10.0, 0.4, [(0.0, 3.0), (3.0, 6.0), (6.0, 10.0)]),
        ([6.0, 3.0, 3.0], 10.0, 0.4, [(0.0, 3.0), (3.0, 6.0), (6.0, 10.0)]),  # unsorted, dup
        # A short middle shot merges into the one before it.
        ([3.0, 3.2], 10.0, 0.4, [(0.0, 3.2), (3.2, 10.0)]),
        # A short last shot merges into the one before it.
        ([9.8], 10.0, 0.4, [(0.0, 10.0)]),
        # A short first shot has no predecessor, so it folds forward.
        ([0.2, 5.0], 10.0, 0.4, [(0.0, 5.0), (5.0, 10.0)]),
        # Exactly min_shot long is kept; a hair shorter merges into the shot before.
        ([2.0, 2.5], 10.0, 0.5, [(0.0, 2.0), (2.0, 2.5), (2.5, 10.0)]),
        ([2.0, 2.49], 10.0, 0.5, [(0.0, 2.49), (2.49, 10.0)]),
        # Cuts at 0, before 0, at the duration, or past it are ignored.
        ([0.0, -1.0, 5.0, 10.0, 12.0], 10.0, 0.4, [(0.0, 5.0), (5.0, 10.0)]),
        # A clip shorter than min_shot stays one shot.
        ([], 0.2, 0.4, [(0.0, 0.2)]),
    ],
)
def test_shot_boundaries(cuts, duration, min_shot, expected):
    assert _shot_boundaries(cuts, duration, min_shot) == expected


# ---------------------------------------------------------------------------
# Filtergraphs
# ---------------------------------------------------------------------------


def test_cut_aware_filtergraph_two_shots():
    graph = _cut_aware_filtergraph(
        [(0.0, 2.5), (2.5, 5.0)],
        [(450, 800, 735, 220), (608, 1080, 656, 0)],
    )
    assert graph == (
        "[0:v]trim=start=0.000:end=2.500,setpts=PTS-STARTPTS,"
        "crop=450:800:735:220,scale=1080:1920:flags=lanczos,setsar=1[v0];"
        "[0:v]trim=start=2.500:end=5.000,setpts=PTS-STARTPTS,"
        "crop=608:1080:656:0,scale=1080:1920:flags=lanczos,setsar=1[v1];"
        "[v0][v1]concat=n=2:v=1:a=0[outv]"
    )


def test_cut_aware_filtergraph_rejects_mismatched_crops():
    with pytest.raises(ValueError):
        _cut_aware_filtergraph([(0.0, 1.0), (1.0, 2.0)], [(1, 1, 0, 0)])


def test_split_stack_filtergraph_two_tiles():
    layout = gallery.StackLayout(
        top=gallery.Rect(187, 30, 705, 705),
        bottom=gallery.Rect(187, 1015, 705, 705),
        band_top_px=735,
        band_height_px=280,
    )
    crops = [gallery.Rect(100, 50, 400, 400), gallery.Rect(1100, 60, 380, 380)]
    graph = _split_stack_filtergraph(crops, layout, LayoutSpec())
    box = "w=705:h=705:color=0xD4AF37@0.85:t=3"
    assert graph == (
        "[0:v]split=3[bg][s0][s1];"
        "[bg]crop=ih*1080/1920:ih,scale=1080:1920:flags=bilinear,"
        "boxblur=25:2,eq=brightness=-0.30:saturation=0.55,setsar=1[bgv];"
        "[s0]crop=400:400:100:50,scale=705:705:flags=lanczos,setsar=1[p0];"
        "[s1]crop=380:380:1100:60,scale=705:705:flags=lanczos,setsar=1[p1];"
        "[bgv][p0]overlay=187:30[o0];"
        "[o0][p1]overlay=187:1015[o1];"
        f"[o1]drawbox=x=187:y=30:{box},drawbox=x=187:y=1015:{box},"
        "format=yuv420p[outv]"
    )


# ---------------------------------------------------------------------------
# _ffmpeg_reason (the stderr-present and plain-exception branches are pinned
# in test_transcript_hardening_edges.py)
# ---------------------------------------------------------------------------


def test_ffmpeg_reason_keeps_only_the_last_400_chars_of_stderr():
    err = subprocess.CalledProcessError(1, ["ffmpeg"], stderr="a" * 500 + "TAIL  \n")
    reason = _ffmpeg_reason(err)
    assert reason == f"{err}: " + "a" * 396 + "TAIL"


def test_ffmpeg_reason_replaces_undecodable_bytes():
    err = subprocess.CalledProcessError(1, ["ffmpeg"], stderr=b"bad \xff byte")
    assert _ffmpeg_reason(err) == f"{err}: bad \ufffd byte"


def test_ffmpeg_reason_without_stderr_is_the_plain_message():
    err = subprocess.CalledProcessError(1, ["ffmpeg"])
    assert _ffmpeg_reason(err) == str(err)


def _fake_ffmpeg(monkeypatch: pytest.MonkeyPatch, returncode: int, stderr: str) -> None:
    monkeypatch.setattr(cut_aware, "resolve_executable", lambda name: name)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(
            cmd, returncode, stdout="", stderr=stderr
        ),
    )


def test_detect_cuts_reads_cut_times_and_stays_silent(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _fake_ffmpeg(monkeypatch, 0, "n:0 pts_time:0 x\nn:1 pts_time:4.5 x\nn:2 pts_time:2.25 x")
    with caplog.at_level(logging.WARNING, logger="shortsmith.reframe.cut_aware"):
        assert cut_aware._detect_cuts(Path("clip.mp4"), Config()) == [2.25, 4.5]
    assert caplog.text == ""


def test_detect_cuts_warns_when_scene_detection_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _fake_ffmpeg(monkeypatch, 1, "clip.mp4: Invalid data found when processing input")
    with caplog.at_level(logging.WARNING, logger="shortsmith.reframe.cut_aware"):
        assert cut_aware._detect_cuts(Path("clip.mp4"), Config()) == []
    assert "Scene detection failed for clip.mp4 (exit 1); using the 0 cut(s) it reported" in (
        caplog.text
    )


def test_detect_cuts_keeps_cuts_printed_before_ffmpeg_failed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _fake_ffmpeg(monkeypatch, 1, "n:0 pts_time:3 x\nn:1 pts_time:1.5 x\nbroken")
    with caplog.at_level(logging.WARNING, logger="shortsmith.reframe.cut_aware"):
        assert cut_aware._detect_cuts(Path("clip.mp4"), Config()) == [1.5, 3.0]
    assert "using the 2 cut(s) it reported" in caplog.text


def test_detect_cuts_passes_the_clip_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake(cmd, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cut_aware, "resolve_executable", lambda name: name)
    monkeypatch.setattr(subprocess, "run", fake)
    cut_aware._detect_cuts(Path("clip.mp4"), Config())
    assert seen["timeout"] == CLIP_TIMEOUT_S


def test_detect_cuts_treats_a_timeout_as_a_failed_scan(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], stderr="n:0 pts_time:2.5 x")

    monkeypatch.setattr(cut_aware, "resolve_executable", lambda name: name)
    monkeypatch.setattr(subprocess, "run", hang)
    with caplog.at_level(logging.WARNING, logger="shortsmith.reframe.cut_aware"):
        assert cut_aware._detect_cuts(Path("clip.mp4"), Config()) == [2.5]
    assert "Scene detection failed for clip.mp4 (exit 124); using the 1 cut(s)" in caplog.text
