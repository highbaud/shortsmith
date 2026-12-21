"""Tests for the split-stack pieces of render_remotion: where a logo badge
goes, and that a broken layout preset stops the render instead of letting
captions fall onto a face."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from shortsmith.gallery import stack_layout
from shortsmith.layouts import load_preset
from shortsmith.rendering.render_remotion import _split_stack as ss


def test_badge_sits_on_the_backdrop_beside_the_top_square_below_the_top_bar() -> None:
    layout = load_preset("two-speaker-stack").layout()
    anchor = ss.logo_badge_anchor(layout)
    assert anchor == {"x": 33, "y": 158, "size": 120}
    assert anchor["x"] + anchor["size"] <= layout.top.x, "never inside the top square"
    assert anchor["y"] >= ss.BADGE_TOP_CLEAR, "never under a platform's top bar"
    assert anchor["y"] + anchor["size"] <= layout.top.y + layout.top.h


def test_no_anchor_when_the_backdrop_beside_the_squares_is_too_narrow() -> None:
    edge_to_edge = stack_layout(850)  # squares 115px from the frame edge
    assert ss.logo_badge_anchor(edge_to_edge) is None


def test_only_logo_badges_count_as_badges() -> None:
    assert ss._is_badge({"type": "logo", "mode": "badge"})
    assert not ss._is_badge({"type": "logo", "mode": "full"})
    assert not ss._is_badge({"type": "logo"})
    assert not ss._is_badge({"type": "person", "mode": "badge"})


def _short(tmp_path: Path, clip: dict) -> Path:
    src = tmp_path / "src"
    short = src / "short-01-topic"
    short.mkdir(parents=True, exist_ok=True)
    (src / "_clips.json").write_text(json.dumps([{"rank": 1, **clip}]), encoding="utf-8")
    return short


def test_broken_layout_preset_stops_the_render(tmp_path: Path) -> None:
    short = _short(tmp_path, {"layout": "split-stack", "layout_preset": "no-such-preset"})
    with pytest.raises(ss.LayoutPresetError, match="no-such-preset"):
        ss.split_stack_layout(short)


def test_split_stack_clip_loads_its_preset(tmp_path: Path) -> None:
    short = _short(tmp_path, {"layout": "split-stack"})
    layout = ss.split_stack_layout(short)
    assert layout is not None and layout.top.w == 705


def test_other_layouts_have_no_split_stack_geometry(tmp_path: Path) -> None:
    assert ss.split_stack_layout(_short(tmp_path, {"layout": "static"})) is None
    assert ss.split_stack_layout(_short(tmp_path, {})) is None
