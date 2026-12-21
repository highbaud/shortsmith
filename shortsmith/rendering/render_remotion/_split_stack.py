"""Read a split-stack short's layout and place its badge, captions, and name chips."""

from __future__ import annotations

import logging
from pathlib import Path

from shortsmith.gallery import StackLayout
from shortsmith.records import CaptionBand

from .. import project_inputs

log = logging.getLogger(__name__)

BADGE_SIZE = 120

BADGE_MIN_SIZE = 72

BADGE_MARGIN = 24

BADGE_TOP_CLEAR = 134  # 0.07 * 1920


class LayoutPresetError(RuntimeError):
    """A split-stack clip whose layout preset cannot be loaded."""


def split_stack_layout(short_dir: Path) -> StackLayout | None:
    """The saved stacked layout for this short, or None if it is not one.

    A split-stack clip whose preset cannot be loaded is an error, not a
    fallback: without the geometry the captions would be placed face-aware,
    which on a stacked frame means on top of one of the two faces.
    """
    clip = project_inputs.clip_for(short_dir)
    if not clip or str(clip.get("layout", "")).lower() != "split-stack":
        return None
    from shortsmith.config import Config
    from shortsmith.layouts import load_preset

    preset = clip.get("layout_preset") or Config().split_stack_preset
    try:
        return load_preset(preset).layout()
    except (FileNotFoundError, ValueError, KeyError, TypeError) as e:
        raise LayoutPresetError(
            f"{short_dir.name}: split-stack layout preset {preset!r} cannot be loaded "
            f"({e}). Captions would land on a face, so this render stops here. Fix "
            "templates/layouts/ or the clip's layout_preset."
        ) from e


def logo_badge_anchor(layout: StackLayout) -> dict | None:
    """Where a logo badge sits on a split-stack short, in px, or None when the
    backdrop beside the panels is too narrow for a mark."""
    gutter = layout.top.x
    size = min(BADGE_SIZE, gutter - 2 * BADGE_MARGIN)
    if size < BADGE_MIN_SIZE:
        return None
    return {
        "x": (gutter - size) // 2,
        "y": max(layout.top.y, BADGE_TOP_CLEAR) + BADGE_MARGIN,
        "size": size,
    }


def _is_badge(slide: dict) -> bool:
    return slide.get("type") == "logo" and slide.get("mode") == "badge"


def clip_caption_band(short_dir: Path) -> CaptionBand | None:
    """Caption band dictated by the clip spec, or None to auto-place it.

    Split-stack shorts put a speaker square at the top AND bottom of the frame,
    so face-aware placement has nowhere safe to go: it would drop captions onto
    one of the two faces. The layout already reserves the middle gap for them,
    so use it. An explicit `caption_band` in the clip spec beats everything.
    """
    clip = project_inputs.clip_for(short_dir)
    if not clip:
        return None
    explicit = clip.get("caption_band")
    if isinstance(explicit, dict) and "top" in explicit and "bottom" in explicit:
        return {"top": float(explicit["top"]), "bottom": float(explicit["bottom"])}
    layout = split_stack_layout(short_dir)
    return layout.caption_band if layout else None


def speaker_panels(short_dir: Path) -> list[dict]:
    """Panel rectangles (top, bottom) for a split-stack short.

    Passed to the template explicitly rather than re-derived there from the
    caption band: once the layout gained safe-area margins, the band no longer
    implies where the panels are, and inferring it put the lower name chip on
    the speaker's forehead.
    """
    layout = split_stack_layout(short_dir)
    if not layout:
        return []
    return [{"x": r.x, "y": r.y, "w": r.w, "h": r.h} for r in (layout.top, layout.bottom)]


def speaker_labels(short_dir: Path) -> list[dict]:
    """Name chips for a split-stack short, from the clip spec's `speakers` list
    (top speaker first). Empty for every other layout."""
    clip = project_inputs.clip_for(short_dir)
    if not clip:
        return []
    names = clip.get("speakers") or []
    if not isinstance(names, list):
        return []
    positions = ("top", "bottom")
    return [
        {"name": str(n).strip(), "position": positions[i]}
        for i, n in enumerate(names[:2])
        if str(n).strip()
    ]


def drop_badges(broll: list[dict]) -> list[dict]:
    dropped = sum(1 for s in broll if _is_badge(s))
    if not dropped:
        return broll
    log.warning("split-stack: no backdrop room beside the panels; dropping %d logo badge(s)", dropped)
    return [s for s in broll if not _is_badge(s)]
