"""Pin scripts/render_all.py: project discovery, render loop, failure exit codes."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from scripts import render_all


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    auto = tmp_path / "auto"
    auto.mkdir()
    work = tmp_path / "work"
    kit = tmp_path / "kit"
    monkeypatch.setattr(render_all, "AUTO_SHORTS_ROOT", auto)
    monkeypatch.setattr(render_all, "WORK_ROOT", work)
    monkeypatch.setattr(render_all, "KIT_ROOT", kit)
    return auto, work, kit


def test_missing_auto_shorts_root_returns_one_and_renders_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(render_all, "AUTO_SHORTS_ROOT", tmp_path / "absent")
    monkeypatch.setattr(render_all, "render_project", lambda *a: pytest.fail("rendered"))

    with caplog.at_level(logging.ERROR, logger="render"):
        assert render_all.main() == 1

    assert "auto-shorts root not found" in caplog.text


def test_all_renders_ok_returns_zero_and_passes_kit_root_in_sorted_order(env, monkeypatch) -> None:
    auto, work, kit = env
    (auto / "b-src").mkdir()
    (auto / "a-src").mkdir()
    (auto / "stray.txt").write_text("not a dir")
    selected: list[tuple[str, Path]] = []
    rendered: list[tuple[Path, Path]] = []

    def select(src: Path, work_root: Path) -> list[Path]:
        selected.append((src.name, work_root))
        return [src / "short-01-x", src / "short-02-y"]

    def render(proj: Path, kit_root: Path, log: logging.Logger) -> bool:
        rendered.append((proj, kit_root))
        return True

    monkeypatch.setattr(render_all, "select_projects", select)
    monkeypatch.setattr(render_all, "render_project", render)

    assert render_all.main() == 0

    assert selected == [("a-src", work), ("b-src", work)]
    assert [p.parent.name + "/" + p.name for p, _ in rendered] == [
        "a-src/short-01-x",
        "a-src/short-02-y",
        "b-src/short-01-x",
        "b-src/short-02-y",
    ]
    assert {k for _, k in rendered} == {kit}


def test_failed_render_is_reported_and_remaining_projects_still_render(
    env, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    auto, _, _ = env
    (auto / "src").mkdir()
    monkeypatch.setattr(
        render_all, "select_projects", lambda s, w: [s / "short-01-a", s / "short-02-b"]
    )
    seen: list[str] = []

    def render(proj: Path, kit_root: Path, log: logging.Logger) -> bool:
        seen.append(proj.name)
        return proj.name != "short-01-a"

    monkeypatch.setattr(render_all, "render_project", render)

    with caplog.at_level(logging.ERROR, logger="render"):
        assert render_all.main() == 1

    assert seen == ["short-01-a", "short-02-b"]
    assert "FAILED: 1 projects" in caplog.text
    assert "  - src/short-01-a" in caplog.text


def test_selection_error_marks_source_failed_but_other_sources_still_render(
    env, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    auto, _, _ = env
    (auto / "bad").mkdir()
    (auto / "good").mkdir()

    def select(src: Path, work_root: Path) -> list[Path]:
        if src.name == "bad":
            raise ValueError("no picks")
        return [src / "short-01-a"]

    rendered: list[str] = []
    monkeypatch.setattr(render_all, "select_projects", select)
    monkeypatch.setattr(
        render_all, "render_project", lambda p, k, log: rendered.append(p.name) or True
    )

    with caplog.at_level(logging.ERROR, logger="render"):
        assert render_all.main() == 1

    assert rendered == ["short-01-a"]
    assert "FAIL project selection bad: no picks" in caplog.text
    assert "  - bad" in caplog.text


def test_failure_list_is_capped_at_twenty_names(env, monkeypatch, caplog) -> None:
    auto, _, _ = env
    (auto / "src").mkdir()
    monkeypatch.setattr(
        render_all, "select_projects", lambda s, w: [s / f"short-{i:02d}-a" for i in range(25)]
    )
    monkeypatch.setattr(render_all, "render_project", lambda p, k, log: False)

    with caplog.at_level(logging.ERROR, logger="render"):
        assert render_all.main() == 1

    assert "FAILED: 25 projects" in caplog.text
    assert caplog.text.count("  - src/short-") == 20


def test_empty_auto_shorts_root_renders_nothing_and_returns_zero(env, monkeypatch) -> None:
    monkeypatch.setattr(render_all, "render_project", lambda *a: pytest.fail("rendered"))

    assert render_all.main() == 0
