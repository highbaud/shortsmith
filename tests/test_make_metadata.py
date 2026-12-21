"""Pin scripts/make_metadata.py helpers and main() paths beyond the happy path."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import make_metadata as mm


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    auto = tmp_path / "auto"
    auto.mkdir()
    all_dir = tmp_path / "all"
    monkeypatch.setattr(mm, "AUTO_SHORTS_ROOT", auto)
    monkeypatch.setattr(mm, "ALL_DIR", all_dir)
    monkeypatch.setattr(mm.project_inputs, "probe_duration", lambda p: pytest.fail("probed"))
    return auto, all_dir


def _project(root: Path, source: str = "src", name: str = "short-01-topic") -> Path:
    proj = root / source / name
    proj.mkdir(parents=True)
    return proj


def _broll(proj: Path, payload: object) -> None:
    (proj / "broll.auto.json").write_text(json.dumps(payload))


def test_broll_keywords_missing_file_returns_empty(tmp_path: Path) -> None:
    assert mm._broll_keywords(tmp_path) == []


def test_broll_keywords_first_matching_key_wins_and_blanks_are_skipped(tmp_path: Path) -> None:
    _broll(
        tmp_path,
        {
            "slides": [
                {"entity": " Ripple ", "name": "ignored"},
                {"entity": "  ", "name": "Alice"},
                {"query": "bitcoin"},
                {"subject": 5, "text": "Caption text"},
                {"other": "x"},
                "not a dict",
            ]
        },
    )

    assert mm._broll_keywords(tmp_path) == ["Ripple", "Alice", "bitcoin", "Caption text"]


def test_broll_keywords_dedupe_is_case_insensitive_and_keeps_first_spelling(tmp_path: Path) -> None:
    _broll(
        tmp_path,
        [{"entity": "Ripple"}, {"name": "RIPPLE"}, {"label": "Alice"}, {"entity": "ripple"}],
    )

    assert mm._broll_keywords(tmp_path) == ["Ripple", "Alice"]


@pytest.mark.parametrize("raw", ["{broken", "\xff"])
def test_broll_keywords_unreadable_file_warns_and_returns_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], raw: str
) -> None:
    (tmp_path / "broll.auto.json").write_bytes(raw.encode("latin-1"))

    assert mm._broll_keywords(tmp_path) == []
    assert f"warning: {tmp_path.name}: broll.auto.json unreadable" in capsys.readouterr().out


def test_broll_keywords_non_list_slides_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _broll(tmp_path, {"slides": "oops"})

    assert mm._broll_keywords(tmp_path) == []
    assert "broll.auto.json must contain a slide list" in capsys.readouterr().out


def test_description_prefers_stripped_caption_file_over_clip_caption(tmp_path: Path) -> None:
    (tmp_path / "caption.txt").write_text("\n From file \n", encoding="utf-8")

    assert mm._description(tmp_path, {"instagram_caption": "From clip"}) == "From file"


@pytest.mark.parametrize(
    ("clip", "expected"),
    [
        ({"instagram_caption": "  From clip "}, "From clip"),
        ({"instagram_caption": None}, ""),
        ({}, ""),
    ],
)
def test_description_falls_back_to_clip_caption_or_empty(
    tmp_path: Path, clip: dict, expected: str
) -> None:
    assert mm._description(tmp_path, clip) == expected


def test_thumbnail_path_prefers_consolidated_jpg_then_local_thumb_then_none(
    env, tmp_path: Path
) -> None:
    _, all_dir = env
    proj = _project(tmp_path / "p")

    assert mm._thumbnail_path(proj) is None

    (proj / "renders").mkdir()
    (proj / "renders" / "thumb.jpg").write_bytes(b"local")
    assert mm._thumbnail_path(proj) == str(proj / "renders" / "thumb.jpg")

    all_dir.mkdir()
    (all_dir / "src__short-01-topic.jpg").write_bytes(b"all")
    assert mm._thumbnail_path(proj) == str(all_dir / "src__short-01-topic.jpg")


def test_build_project_metadata_ignores_folder_not_named_short_rank(env, tmp_path: Path) -> None:
    proj = _project(tmp_path, name="notes-01-x")

    assert mm.build_project_metadata(proj, {1: {"hook_text": "T"}}) is None


def test_build_project_metadata_without_clip_or_media_has_empty_fields(env, tmp_path: Path) -> None:
    proj = _project(tmp_path, name="short-07-x")

    assert mm.build_project_metadata(proj, {}) == {
        "source": "src",
        "short": "short-07-x",
        "rank": 7,
        "title": "",
        "label": "",
        "description": "",
        "summary": "",
        "keywords": [],
        "callouts": [],
        "viral_score": None,
        "duration_seconds": None,
        "width": 1080,
        "height": 1920,
        "thumbnail": None,
        "deliverable": None,
    }


def test_build_project_metadata_skips_blank_callouts_and_dedupes_exact_overline(
    env, tmp_path: Path
) -> None:
    proj = _project(tmp_path)
    _broll(proj, [{"entity": "Finance"}, {"entity": "Bank"}])
    clip = {
        "hook": {"overline": " Finance "},
        "hook_text": " Big\u2014news ",
        "callouts": [{"text": "50\u201360"}, {"text": ""}, {"other": 1}],
    }

    got = mm.build_project_metadata(proj, {1: clip})

    assert got["keywords"] == ["Finance", "Bank"]
    assert got["callouts"] == ["50-60"]
    assert got["title"] == "Big, news"
    assert got["label"] == "Finance"


def test_build_project_metadata_overline_dedupe_ignores_case(env, tmp_path: Path) -> None:
    proj = _project(tmp_path)
    _broll(proj, [{"entity": "finance"}])

    got = mm.build_project_metadata(proj, {1: {"hook": {"overline": "Finance"}}})

    # The b-roll keywords already dedupe without regard to case; the overline now does too.
    assert got["keywords"] == ["finance"]


def test_build_project_metadata_rounds_probed_duration_to_two_places(
    env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _project(tmp_path)
    (proj / "renders").mkdir()
    final = proj / "renders" / "final_remotion.mp4"
    final.write_bytes(b"v")
    monkeypatch.setattr(mm.project_inputs, "probe_duration", lambda p: 7.004)

    got = mm.build_project_metadata(proj, {})

    assert got["duration_seconds"] == 7.0
    assert got["deliverable"] == str(final)


def test_main_unreadable_clips_file_warns_and_still_writes_empty_metadata(
    env, capsys: pytest.CaptureFixture[str]
) -> None:
    auto, _ = env
    proj = _project(auto)
    (proj.parent / "_clips.json").write_text("{nope")

    assert mm.main() == 0

    out = capsys.readouterr().out
    assert "warning: src: _clips.json unreadable" in out
    assert out.endswith("Wrote metadata.json for 1 shorts.\n")
    assert json.loads((proj / "metadata.json").read_text())["title"] == ""


def test_main_only_clips_with_rank_are_matched_and_non_short_dirs_are_skipped(env, capsys) -> None:
    auto, _ = env
    proj = _project(auto, name="short-02-b")
    _project(auto, name="other-02-b")
    (auto / "stray.txt").write_text("x")
    (proj.parent / "_clips.json").write_text(
        json.dumps(
            [
                {"hook_text": "No rank"},
                "junk",
                {"rank": 2, "hook_text": "Two"},
            ]
        )
    )

    assert mm.main() == 0

    assert json.loads((proj / "metadata.json").read_text())["title"] == "Two"
    assert not (proj.parent / "other-02-b" / "metadata.json").exists()
    assert capsys.readouterr().out == "Wrote metadata.json for 1 shorts.\n"


def test_main_does_not_write_consolidated_copy_when_all_dir_is_absent(env) -> None:
    auto, all_dir = env
    _project(auto)

    assert mm.main() == 0

    assert not all_dir.exists()


def test_main_rerun_overwrites_existing_metadata(env) -> None:
    auto, all_dir = env
    all_dir.mkdir()
    proj = _project(auto)
    (proj / "metadata.json").write_text("stale")
    (proj.parent / "_clips.json").write_text('[{"rank": 1, "hook_text": "Fresh"}]')

    assert mm.main() == 0

    assert json.loads((proj / "metadata.json").read_text())["title"] == "Fresh"
    assert json.loads((all_dir / "src__short-01-topic.json").read_text())["title"] == "Fresh"


def test_main_bad_rank_skips_only_that_clip(env, capsys) -> None:
    auto, _ = env
    proj = _project(auto, name="short-03-c")
    (proj.parent / "_clips.json").write_text(
        json.dumps(
            [
                {"rank": 1, "hook_text": "One"},
                {"rank": "x", "hook_text": "Bad"},
                {"rank": 3, "hook_text": "Three"},
            ]
        )
    )

    assert mm.main() == 0

    # One bad rank used to drop every clip listed after it, so rank 3 lost its title.
    assert json.loads((proj / "metadata.json").read_text())["title"] == "Three"
    assert "clip with invalid rank 'x' skipped" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("raw_rank", "shown"),
    [("Infinity", "inf"), ("true", "True"), ("2.7", "2.7"), ('"3"', "'3'")],
)
def test_main_non_integer_rank_is_skipped_with_warning(
    env, capsys, raw_rank: str, shown: str
) -> None:
    auto, _ = env
    one = _project(auto, name="short-01-a")
    three = _project(auto, name="short-03-c")
    # Raw text: json.dumps would not let a test write a bare `Infinity` or `true` rank.
    (one.parent / "_clips.json").write_text(
        '[{"rank": 1, "hook_text": "One"},'
        f' {{"rank": {raw_rank}, "hook_text": "Bad"}},'
        ' {"rank": 3, "hook_text": "Three"}]'
    )

    assert mm.main() == 0

    assert json.loads((one / "metadata.json").read_text())["title"] == "One"
    assert json.loads((three / "metadata.json").read_text())["title"] == "Three"
    assert f"warning: src: clip with invalid rank {shown} skipped" in capsys.readouterr().out
