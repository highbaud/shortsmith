"""Pin finalize's move, hold, and copy conditions that other tests do not cover."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import pytest

from shortsmith._process import CLIP_TIMEOUT_S, CommandFailed
from shortsmith.config import Config
from shortsmith.rendering import finalize, finalize_exports


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    auto = tmp_path / "kit" / "projects"
    project = auto / "source" / "short-01-current"
    (project / "renders").mkdir(parents=True)
    wd = tmp_path / "work" / "source"
    wd.mkdir(parents=True)
    (wd / "clips.json").write_text('[{"rank": 1, "slug": "current"}]', encoding="utf-8")
    finals = tmp_path / "kit" / "renders" / "_all"
    finals.mkdir(parents=True)
    exported = finals / "source__short-01-current.mp4"
    exported.write_bytes(b"old export")
    monkeypatch.setattr(finalize_exports, "AUTO_SHORTS_ROOT", auto)
    monkeypatch.setattr(finalize_exports, "WORK_ROOT", tmp_path / "work")
    monkeypatch.setattr(finalize_exports, "KIT_RENDERS", finals.parent)
    monkeypatch.setattr(finalize_exports, "ALL_DIR", finals)
    return {
        "project": project,
        "wd": wd,
        "finals": finals,
        "exported": exported,
        "held": finals.parent / "_held",
    }


def _manifest(library: dict, words_path: str | None = None) -> None:
    (library["wd"] / "cut_manifests.json").write_text(
        json.dumps([{"rank": 1, "words_path": words_path}]), encoding="utf-8"
    )


def test_unreadable_words_hold_the_export_and_fail_as_state_error(library: dict) -> None:
    (library["project"] / "renders" / "final_remotion.mp4").write_bytes(b"render")
    words = library["wd"] / "words.json"
    words.write_text("{broken", encoding="utf-8")
    _manifest(library, str(words))
    with pytest.raises(RuntimeError, match=r"^SFX state failed for: source/short-01-current\."):
        finalize.phase1_sfx(Config(), {})
    assert not library["exported"].exists()
    assert (library["held"] / library["exported"].name).read_bytes() == b"old export"


def test_unmixed_result_removes_temp_file_and_holds_export(
    library: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (library["project"] / "renders" / "final_remotion.mp4").write_bytes(b"render")
    _manifest(library)
    monkeypatch.setattr(finalize, "_probe_duration", lambda _path: 10.0)

    def no_mix(_final, _events, _map, tmp: Path, _cfg) -> None:
        tmp.write_bytes(b"partial")
        raise CommandFailed("SFX mix failed for final_remotion.mp4: boom")

    monkeypatch.setattr(finalize.sfx, "apply_sfx", no_mix)
    with pytest.raises(RuntimeError, match=r"^SFX failed for: source/short-01-current\."):
        finalize.phase1_sfx(Config(), {})
    renders = library["project"] / "renders"
    assert not (renders / "_sfx_tmp.mp4").exists()
    assert not (renders / "final_sfx.mp4").exists()
    assert (library["held"] / library["exported"].name).read_bytes() == b"old export"


def test_successful_mix_replaces_final_sfx(library: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    (library["project"] / "renders" / "final_remotion.mp4").write_bytes(b"render")
    _manifest(library)
    monkeypatch.setattr(finalize, "_probe_duration", lambda _path: 10.0)

    def mix(_final, _events, _map, tmp: Path, _cfg) -> None:
        tmp.write_bytes(b"mixed")

    monkeypatch.setattr(finalize.sfx, "apply_sfx", mix)
    assert finalize.phase1_sfx(Config(), {}) == 1
    renders = library["project"] / "renders"
    assert (renders / "final_sfx.mp4").read_bytes() == b"mixed"
    assert not (renders / "_sfx_tmp.mp4").exists()
    assert library["exported"].read_bytes() == b"old export"


def test_clip_without_a_render_is_skipped_without_error(library: dict) -> None:
    _manifest(library)
    assert finalize.phase1_sfx(Config(), {}) == 0
    assert library["exported"].read_bytes() == b"old export"


def test_consolidation_copies_caption_and_credits(
    library: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = library["project"]
    (project / "renders" / "final_sfx.mp4").write_bytes(b"new mix")
    (project / "caption.txt").write_text("caption", encoding="utf-8")
    (project / "renders" / "source-credits.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(finalize, "_qa_streams", lambda _path: (True, 1080, 1920))
    assert finalize.phase2_consolidate() == 1
    finals = library["finals"]
    assert library["exported"].read_bytes() == b"new mix"
    assert (finals / "source__short-01-current.txt").read_text(encoding="utf-8") == "caption"
    assert (finals / "source__short-01-current.sources.json").read_text(encoding="utf-8") == "[]"


def test_skip_sfx_with_only_a_sound_mix_exports_that_mix(
    library: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (library["project"] / "renders" / "final_sfx.mp4").write_bytes(b"only mix")
    monkeypatch.setattr(finalize, "_qa_streams", lambda _path: (True, 1080, 1920))
    assert finalize.phase2_consolidate(allow_unmixed=True) == 1
    assert library["exported"].read_bytes() == b"only mix"


def test_no_deliverable_leaves_the_export_alone(library: dict) -> None:
    assert finalize.phase2_consolidate() == 0
    assert finalize.phase2_consolidate(allow_unmixed=True) == 0
    assert library["exported"].read_bytes() == b"old export"


def test_qa_probe_failure_is_logged_and_fails_qa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def failing_ffprobe(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(finalize, "resolve_executable", lambda name: name)
    monkeypatch.setattr(finalize.subprocess, "run", failing_ffprobe)

    with caplog.at_level(logging.WARNING, logger=finalize.__name__):
        assert finalize._qa_streams(tmp_path / "clip.mp4") == (False, 0, 0)

    assert "QA probe failed for clip.mp4" in caplog.text


def test_qa_probe_passes_the_clip_deadline_and_a_timeout_fails_qa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[dict] = []

    def hanging_ffprobe(cmd, **kwargs):
        seen.append(kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(finalize, "resolve_executable", lambda name: name)
    monkeypatch.setattr(finalize.subprocess, "run", hanging_ffprobe)

    with caplog.at_level(logging.WARNING, logger=finalize.__name__):
        assert finalize._qa_streams(tmp_path / "clip.mp4") == (False, 0, 0)

    assert seen[0]["timeout"] == CLIP_TIMEOUT_S
    assert "QA probe failed for clip.mp4" in caplog.text
