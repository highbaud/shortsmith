"""Pin scripts/make_thumbnails.py: hook time, ffmpeg steps, skip rules, CLI flags."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import make_thumbnails as mt
from shortsmith._process import CLIP_TIMEOUT_S


class FakeFfmpeg:
    """Stands in for subprocess.run: records commands, writes the output file."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.timeouts: list[object] = []

    def __call__(self, cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        self.commands.append(cmd)
        self.timeouts.append(kwargs.get("timeout"))
        out = Path(cmd[-1])
        out.write_bytes(b"out:" + out.name.encode())
        return subprocess.CompletedProcess(cmd, 0)

    @property
    def outputs(self) -> list[str]:
        return [Path(c[-1]).name for c in self.commands]


@pytest.fixture
def ffmpeg(monkeypatch: pytest.MonkeyPatch) -> FakeFfmpeg:
    fake = FakeFfmpeg()
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(mt, "resolve_executable", lambda name: name)
    return fake


@pytest.fixture
def short(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    auto = tmp_path / "auto"
    proj = auto / "src" / "short-01-topic"
    (proj / "renders").mkdir(parents=True)
    (proj / "renders" / "final_sfx.mp4").write_bytes(b"original")
    monkeypatch.setattr(mt, "AUTO_SHORTS_ROOT", auto)
    monkeypatch.setattr(mt, "ALL_DIR", tmp_path / "no-all-dir")
    monkeypatch.setattr(mt.project_inputs, "probe_duration", lambda p: 20.0)
    monkeypatch.setattr(mt.project_inputs, "overlay_windows", lambda p, d: [])
    return proj


@pytest.mark.parametrize(
    ("windows", "dur", "expected"),
    [
        ([{"start": 0.0, "end": 2.0}], 30.0, 1.0),
        ([{"start": 1.0, "end": 4.0}, {"start": 5.0, "end": 6.0}], 30.0, 2.5),
        ([], 30.0, 1.0),
        ([], 5.0, 0.5),
        ([], 2.0, 0.3),  # floor
        ([{"start": 0.0, "end": 40.0}], 10.0, 9.9),  # capped 0.1s before the end
    ],
)
def test_hook_time_uses_first_overlay_midpoint_with_clamps(
    monkeypatch: pytest.MonkeyPatch, windows: list[dict], dur: float, expected: float
) -> None:
    monkeypatch.setattr(mt.project_inputs, "overlay_windows", lambda p, d: windows)

    assert mt._hook_time(Path("short-01-x"), dur) == pytest.approx(expected)


def test_hook_time_falls_back_and_warns_when_overlay_windows_fail(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(p: Path, d: float) -> list[dict]:
        raise RuntimeError("bad clips")

    monkeypatch.setattr(mt.project_inputs, "overlay_windows", boom)

    assert mt._hook_time(Path("short-01-x"), 30.0) == pytest.approx(1.0)
    assert "short-01-x: could not read overlay windows (bad clips)" in capsys.readouterr().out


def test_apply_thumbnail_with_freeze_runs_four_steps_and_replaces_deliverable(
    ffmpeg: FakeFfmpeg, tmp_path: Path
) -> None:
    r = tmp_path / "renders"
    r.mkdir()
    video = r / "final.mp4"
    video.write_bytes(b"original")
    sidecar = tmp_path / "all" / "x.jpg"

    thumb = mt.apply_thumbnail(video, 1.25, True, sidecar)

    assert thumb == r / "thumb.jpg"
    assert ffmpeg.outputs == ["thumb.jpg", "_freeze.mp4", "_thumb_concat.mp4", "_thumb_poster.mp4"]
    assert ffmpeg.timeouts == [CLIP_TIMEOUT_S] * 4
    assert ffmpeg.commands[0][ffmpeg.commands[0].index("-ss") + 1] == "1.25"
    assert "0.5" == ffmpeg.commands[1][ffmpeg.commands[1].index("-t") + 1]
    assert "1080x1920" in ffmpeg.commands[1]
    assert ffmpeg.commands[3][ffmpeg.commands[3].index("-i") + 1] == str(r / "_thumb_concat.mp4")
    assert video.read_bytes() == b"out:_thumb_poster.mp4"
    assert sidecar.read_bytes() == b"out:thumb.jpg"
    assert sorted(p.name for p in r.iterdir()) == ["final.mp4", "thumb.jpg"]


def test_apply_thumbnail_without_freeze_embeds_poster_from_original(
    ffmpeg: FakeFfmpeg, tmp_path: Path
) -> None:
    video = tmp_path / "v.mp4"
    video.write_bytes(b"original")

    mt.apply_thumbnail(video, 1.0, False, None)

    assert ffmpeg.outputs == ["thumb.jpg", "_thumb_poster.mp4"]
    assert ffmpeg.commands[1][ffmpeg.commands[1].index("-i") + 1] == str(video)
    assert video.read_bytes() == b"out:_thumb_poster.mp4"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["thumb.jpg", "v.mp4"]


def test_apply_thumbnail_sidecar_equal_to_thumb_is_not_copied_onto_itself(
    ffmpeg: FakeFfmpeg, tmp_path: Path
) -> None:
    video = tmp_path / "v.mp4"
    video.write_bytes(b"original")

    mt.apply_thumbnail(video, 1.0, False, tmp_path / "thumb.jpg")

    assert (tmp_path / "thumb.jpg").read_bytes() == b"out:thumb.jpg"


def test_apply_thumbnail_leaves_deliverable_untouched_when_ffmpeg_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail(cmd: list[str], **kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(mt, "resolve_executable", lambda name: name)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"original")

    with pytest.raises(subprocess.CalledProcessError):
        mt.apply_thumbnail(video, 1.0, True, None)

    assert video.read_bytes() == b"original"


def test_make_thumbnail_without_deliverable_returns_false(
    tmp_path: Path, ffmpeg: FakeFfmpeg
) -> None:
    proj = tmp_path / "src" / "short-01-x"
    proj.mkdir(parents=True)

    assert mt.make_thumbnail(proj, True, False) is False
    assert ffmpeg.commands == []


def test_make_thumbnail_writes_marker_and_uses_local_thumb_when_no_all_dir(
    short: Path, ffmpeg: FakeFfmpeg
) -> None:
    assert mt.make_thumbnail(short, False, False) is True

    assert (short / "renders" / ".thumb_done").read_text() == "done\n"
    assert (short / "renders" / "final_sfx.mp4").read_bytes() == b"out:_thumb_poster.mp4"
    assert ffmpeg.commands[0][ffmpeg.commands[0].index("-ss") + 1] == "1.0"


def test_make_thumbnail_refreshes_consolidated_copies_when_all_dir_exists(
    short: Path, ffmpeg: FakeFfmpeg, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    all_dir = tmp_path / "all"
    all_dir.mkdir()
    monkeypatch.setattr(mt, "ALL_DIR", all_dir)

    assert mt.make_thumbnail(short, False, False) is True

    assert (all_dir / "src__short-01-topic.jpg").read_bytes() == b"out:thumb.jpg"
    assert (all_dir / "src__short-01-topic.mp4").read_bytes() == b"out:_thumb_poster.mp4"


def _set_marker(short: Path, marker_mtime: int, video_mtime: int) -> Path:
    video = short / "renders" / "final_sfx.mp4"
    marker = short / "renders" / ".thumb_done"
    marker.write_text("done\n")
    os.utime(video, (video_mtime, video_mtime))
    os.utime(marker, (marker_mtime, marker_mtime))
    return marker


def test_make_thumbnail_skips_when_marker_is_newer_than_deliverable(
    short: Path, ffmpeg: FakeFfmpeg
) -> None:
    _set_marker(short, marker_mtime=2000, video_mtime=1000)

    assert mt.make_thumbnail(short, True, False) is False
    assert ffmpeg.commands == []


def test_make_thumbnail_reruns_when_deliverable_is_newer_than_marker(
    short: Path, ffmpeg: FakeFfmpeg
) -> None:
    _set_marker(short, marker_mtime=1000, video_mtime=2000)

    assert mt.make_thumbnail(short, False, False) is True
    assert len(ffmpeg.commands) == 2


def test_make_thumbnail_force_reruns_despite_current_marker(
    short: Path, ffmpeg: FakeFfmpeg
) -> None:
    _set_marker(short, marker_mtime=2000, video_mtime=1000)

    assert mt.make_thumbnail(short, False, True) is True


def test_main_video_mode_applies_to_one_file_with_hook_time_and_jpg_sidecar(
    ffmpeg: FakeFfmpeg,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"original")
    monkeypatch.setattr(sys, "argv", ["x", "--video", str(video), "--hook-t", "2.5", "--no-freeze"])

    assert mt.main() == 0

    assert ffmpeg.commands[0][ffmpeg.commands[0].index("-ss") + 1] == "2.5"
    assert len(ffmpeg.commands) == 2
    assert (tmp_path / "clip.jpg").read_bytes() == b"out:thumb.jpg"
    assert capsys.readouterr().out == f"Applied thumbnail to {video}\n"


def test_main_batch_counts_thumbnailed_shorts_and_passes_flags(
    short: Path,
    ffmpeg: FakeFfmpeg,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = short.parent / "short-02-other"
    (other / "renders").mkdir(parents=True)  # no mp4 -> skipped
    (short.parent.parent / "notadir.txt").write_text("x")
    monkeypatch.setattr(sys, "argv", ["x", "--no-freeze", "--force"])

    assert mt.main() == 0

    assert capsys.readouterr().out == "Thumbnailed 1 shorts.\n"
    assert len(ffmpeg.commands) == 2  # --no-freeze: thumb + poster only


def test_main_default_batch_freezes_and_ignores_non_short_folders(
    short: Path,
    ffmpeg: FakeFfmpeg,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (short.parent / "other-folder" / "renders").mkdir(parents=True)
    (short.parent / "other-folder" / "renders" / "x.mp4").write_bytes(b"x")
    monkeypatch.setattr(sys, "argv", ["x"])

    assert mt.main() == 0

    assert "_freeze.mp4" in ffmpeg.outputs
    assert capsys.readouterr().out == "Thumbnailed 1 shorts.\n"


def test_apply_thumbnail_cleans_up_temp_files_when_ffmpeg_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = tmp_path / "renders"
    r.mkdir()
    video = r / "final.mp4"
    video.write_bytes(b"original")

    def fail_on_poster(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        out = Path(cmd[-1])
        if out.name == "_thumb_poster.mp4":
            out.write_bytes(b"partial")
            raise subprocess.CalledProcessError(1, cmd)
        out.write_bytes(b"ok")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fail_on_poster)
    monkeypatch.setattr(mt, "resolve_executable", lambda name: name)

    with pytest.raises(subprocess.CalledProcessError):
        mt.apply_thumbnail(video, 1.0, True, None)

    assert video.read_bytes() == b"original"
    assert not (r / "_freeze.mp4").exists()
    assert not (r / "_thumb_concat.mp4").exists()
    assert not (r / "_thumb_poster.mp4").exists()
