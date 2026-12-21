"""Pin scripts/redo_outdated.py: outdated detection, archiving, batch wiring."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import redo_outdated

OLD = 1_000_000_000  # before FIX_CUTOFF_EPOCH (1780002924)
NEW = 1_790_000_000  # after it


def _work_dir(
    root: Path, name: str, *, mtime: int | None, clips: str | None = '[{"rank": 1}]'
) -> Path:
    wd = root / name
    wd.mkdir(parents=True)
    if mtime is not None:
        cm = wd / "cut_manifests.json"
        cm.write_text("{}")
        os.utime(cm, (mtime, mtime))
    if clips is not None:
        (wd / "clips.json").write_text(clips)
    return wd


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.setattr(redo_outdated, "WORK_ROOT", root)
    return root


def test_only_old_manifest_dirs_with_clips_are_outdated(work: Path) -> None:
    old = _work_dir(work, "old", mtime=OLD)
    _work_dir(work, "fresh", mtime=NEW)
    _work_dir(work, "no-manifest", mtime=None)
    _work_dir(work, "old-empty", mtime=OLD, clips="[]")
    (work / "file.txt").write_text("x")

    assert redo_outdated.outdated_work_dirs() == ([old], [])


def test_manifest_exactly_at_cutoff_is_not_outdated(work: Path) -> None:
    _work_dir(work, "edge", mtime=redo_outdated.FIX_CUTOFF_EPOCH)
    before = _work_dir(work, "edge-before", mtime=redo_outdated.FIX_CUTOFF_EPOCH - 1)

    assert redo_outdated.outdated_work_dirs() == ([before], [])


def test_pending_marker_keeps_fresh_or_manifestless_dir_eligible(work: Path) -> None:
    fresh = _work_dir(work, "fresh", mtime=NEW)
    gone = _work_dir(work, "gone", mtime=None)
    (fresh / redo_outdated.PENDING_MARKER).write_text("pending")
    (gone / redo_outdated.PENDING_MARKER).write_text("pending")

    assert redo_outdated.outdated_work_dirs() == ([fresh, gone], [])


@pytest.mark.parametrize("clips", [None, "not json", '["x"]', '{"a": 1}'])
def test_unreadable_clips_are_reported_as_failed_and_skipped(
    work: Path, clips: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    _work_dir(work, "bad", mtime=OLD, clips=clips)
    good = _work_dir(work, "good", mtime=OLD)

    with caplog.at_level(logging.ERROR, logger="redo"):
        assert redo_outdated.outdated_work_dirs() == ([good], ["bad"])

    assert "Cannot load outdated state" in caplog.text


def test_archive_moves_old_manifest_aside_with_timestamp_suffix(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wd = _work_dir(work, "old", mtime=OLD)
    monkeypatch.setattr(redo_outdated, "time", SimpleNamespace(time=lambda: 1234.9))

    redo_outdated.archive_old_outputs(wd)

    assert not (wd / "cut_manifests.json").exists()
    assert (wd / "cut_manifests.json.bak.1234").read_text() == "{}"


def test_archive_keeps_manifest_written_after_the_cutoff(work: Path) -> None:
    wd = _work_dir(work, "fresh", mtime=NEW)

    redo_outdated.archive_old_outputs(wd)

    assert (wd / "cut_manifests.json").exists()
    assert [p.name for p in wd.glob("*.bak.*")] == []


def test_archive_without_manifest_is_a_noop(work: Path) -> None:
    wd = _work_dir(work, "none", mtime=None)

    redo_outdated.archive_old_outputs(wd)

    assert sorted(p.name for p in wd.iterdir()) == ["clips.json"]


def _patch_main(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, result: tuple) -> dict:
    calls: dict = {}

    def run_batch(dirs, **kwargs):
        calls["dirs"] = dirs
        calls["kwargs"] = kwargs
        return result

    for name in ("AUTO_SHORTS_ROOT", "KIT_ROOT", "VIDEO_DIR"):
        monkeypatch.setattr(redo_outdated, name, tmp_path / name)
    monkeypatch.setattr(redo_outdated, "SHORTSMITH_ROOT", tmp_path / "root")
    monkeypatch.setattr(redo_outdated, "run_batch", run_batch)
    return calls


def test_main_runs_batch_from_step_three_with_outdated_dirs(
    work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _work_dir(work, "old", mtime=OLD)
    calls = _patch_main(monkeypatch, tmp_path, ([], [], 1))

    assert redo_outdated.main() == 0

    assert calls["dirs"] == [old]
    kw = calls["kwargs"]
    assert kw["from_step"] == 3
    assert kw["pending_marker"] == ".redo_outdated_pending"
    assert kw["before_pipeline"] is redo_outdated.archive_old_outputs
    assert kw["video_dir"] == tmp_path / "VIDEO_DIR"
    assert kw["output_root"] == tmp_path / "AUTO_SHORTS_ROOT"
    assert kw["kit_root"] == tmp_path / "KIT_ROOT"
    assert kw["project_root"] == tmp_path / "root"


@pytest.mark.parametrize(
    ("result", "state_bad", "code"),
    [(([], ["a"], 0), False, 1), ((["a"], [], 0), False, 1), (([], [], 0), True, 1)],
)
def test_main_returns_one_on_pipeline_render_or_state_failure(
    work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result, state_bad: bool, code: int
) -> None:
    if state_bad:
        _work_dir(work, "bad", mtime=OLD, clips="nope")
    _patch_main(monkeypatch, tmp_path, result)

    assert redo_outdated.main() == code


def test_main_state_failures_are_merged_before_pipeline_failures(
    work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _work_dir(work, "bad", mtime=OLD, clips=json.dumps("x"))
    _patch_main(monkeypatch, tmp_path, (["p"], [], 0))

    with caplog.at_level(logging.INFO, logger="redo"):
        assert redo_outdated.main() == 1

    assert "DONE. pipeline_fail=2 render_fail=0" in caplog.text


def test_main_with_nothing_outdated_returns_zero(
    work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _patch_main(monkeypatch, tmp_path, ([], [], 0))

    assert redo_outdated.main() == 0
    assert calls["dirs"] == []
