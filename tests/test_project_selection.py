"""Which short-NN-slug projects a render run uses."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shortsmith.rendering.project_selection import select_projects


@pytest.fixture
def lib(tmp_path: Path):
    source = tmp_path / "source"
    work = tmp_path / "work"
    source.mkdir()
    for name in ("short-01-alpha", "short-02-beta", "short-02-gamma", "short-03-delta"):
        (source / name).mkdir()
    (source / "short-04-file.txt").write_text("not a dir", encoding="utf-8")
    return source, work


def _write_canonical(lib, clips) -> Path:
    source, work = lib
    path = work / source.name / "clips.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(clips), encoding="utf-8")
    return path


def test_no_metadata_selects_every_project_dir_sorted(lib):
    source, work = lib
    assert [p.name for p in select_projects(source, work)] == [
        "short-01-alpha",
        "short-02-beta",
        "short-02-gamma",
        "short-03-delta",
    ]


def test_picks_with_slugs_select_only_those_projects(lib):
    source, work = lib
    _write_canonical(lib, [{"rank": 3, "slug": "delta"}, {"rank": 2, "slug": "gamma"}])
    assert [p.name for p in select_projects(source, work)] == ["short-02-gamma", "short-03-delta"]


def test_sidecar_in_source_dir_is_used_when_no_canonical_file(lib):
    source, work = lib
    (source / "_clips.json").write_text(json.dumps([{"rank": 1}]), encoding="utf-8")
    assert [p.name for p in select_projects(source, work)] == ["short-01-alpha"]


def test_canonical_file_wins_over_sidecar(lib):
    source, work = lib
    (source / "_clips.json").write_text(json.dumps([{"rank": 1}]), encoding="utf-8")
    _write_canonical(lib, [{"rank": 3}])
    assert [p.name for p in select_projects(source, work)] == ["short-03-delta"]


def test_empty_picks_file_selects_nothing(lib):
    source, work = lib
    _write_canonical(lib, [])
    assert select_projects(source, work) == []


def test_rank_only_pick_with_one_project_needs_no_slug(lib):
    source, work = lib
    _write_canonical(lib, [{"rank": 1}])
    assert [p.name for p in select_projects(source, work)] == ["short-01-alpha"]


def test_rank_with_no_matching_project_selects_nothing(lib):
    source, work = lib
    _write_canonical(lib, [{"rank": 9}])
    assert select_projects(source, work) == []


def test_slug_that_matches_no_project_selects_nothing(lib):
    source, work = lib
    _write_canonical(lib, [{"rank": 2, "slug": "missing"}])
    assert select_projects(source, work) == []


def test_ambiguous_rank_without_slug_raises_and_names_rank(lib):
    source, work = lib
    metadata = _write_canonical(lib, [{"rank": 2}])
    with pytest.raises(ValueError) as exc:
        select_projects(source, work)
    assert str(exc.value) == f"Clip rank 2 is ambiguous in {metadata}; add its slug"


def test_unreadable_metadata_raises_with_path(lib):
    source, work = lib
    path = _write_canonical(lib, [])
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Cannot select current projects from") as exc:
        select_projects(source, work)
    assert str(path) in str(exc.value)


def test_metadata_path_that_is_a_directory_raises(lib):
    source, work = lib
    (work / source.name / "clips.json").mkdir(parents=True)
    with pytest.raises(ValueError, match="Cannot select current projects from"):
        select_projects(source, work)


def test_non_list_json_raises_expected_a_list(lib):
    source, work = lib
    metadata = _write_canonical(lib, {"rank": 1})
    with pytest.raises(ValueError) as exc:
        select_projects(source, work)
    assert str(exc.value) == f"Invalid picks in {metadata}: expected a list of clips"


@pytest.mark.parametrize(
    "clip", [{"rank": 0}, {"rank": -1}, {"rank": "1"}, {"rank": True}, {"rank": 1.0}, {}, "x", None]
)
def test_invalid_rank_raises(lib, clip):
    source, work = lib
    metadata = _write_canonical(lib, [clip])
    with pytest.raises(ValueError, match="Invalid or duplicate clip rank") as exc:
        select_projects(source, work)
    assert str(metadata) in str(exc.value)


def test_duplicate_rank_raises_with_the_rank(lib):
    source, work = lib
    metadata = _write_canonical(lib, [{"rank": 1}, {"rank": 1}])
    with pytest.raises(ValueError) as exc:
        select_projects(source, work)
    assert str(exc.value) == f"Invalid or duplicate clip rank in {metadata}: 1"


@pytest.mark.parametrize(
    "slug",
    [
        "a/b",
        "a\\b",
        "a:b",
        "a*b",
        "a?b",
        'a"b',
        "a<b",
        "a>b",
        "a|b",
        "a\nb",
        "",
        " a",
        "a ",
        ".",
        "..",
        5,
    ],
)
def test_invalid_slug_raises(lib, slug):
    source, work = lib
    metadata = _write_canonical(lib, [{"rank": 1, "slug": slug}])
    with pytest.raises(ValueError) as exc:
        select_projects(source, work)
    assert str(exc.value) == f"Invalid clip slug in {metadata}: {slug!r}"


def test_slug_null_is_treated_as_missing(lib):
    source, work = lib
    _write_canonical(lib, [{"rank": 3, "slug": None}])
    assert [p.name for p in select_projects(source, work)] == ["short-03-delta"]
