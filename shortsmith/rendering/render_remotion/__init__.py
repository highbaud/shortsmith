"""Build the Remotion props for one short, run the render, and expose the CLI."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import tempfile
import webbrowser
from collections.abc import Sequence
from pathlib import Path

from shortsmith._files import atomic_write
from shortsmith._logging import setup_logging
from shortsmith._process import SOURCE_TIMEOUT_S, run_command
from shortsmith.config import REPO_ROOT, Config
from shortsmith.records import TranscriptWord
from shortsmith.vfx import plan_vfx_events

from .. import project_inputs, source_broll
from ._broll_spec import BrollSpecError, merge_broll, validate_broll
from ._caption_band import (
    CAPTION_FONT_PX,
    CAPTION_MAX_WORDS,
    PLATFORM_BANDS,
    auto_band,
    fit_caption_font,
)
from ._split_stack import (
    LayoutPresetError,
    clip_caption_band,
    drop_badges,
    logo_badge_anchor,
    speaker_labels,
    speaker_panels,
    split_stack_layout,
)

log = logging.getLogger(__name__)

REMOTION_DIR = REPO_ROOT / "remotion"

STYLES_DIR = REPO_ROOT / "templates" / "styles"

ENTRY = "src/index.ts"

COMPOSITION = "Short"

FPS = 30


DEFAULT_PALETTE = {
    "primary": "#f5c542",
    "secondary": "#37bdf8",
    "accent": "#34c759",
    "bg": "#07121c",
}

_FILLER_WORDS = {"um", "uh", "uhm", "umm", "uhh", "erm", "mm", "mmm", "hmm"}


def _drop_fillers(words: Sequence[TranscriptWord]) -> list[TranscriptWord]:
    """Remove standalone filler interjections (um/uh/…) from caption words so the
    karaoke captions stay clean. The underlying audio is untouched — this only
    affects what text gets drawn on screen."""
    out = []
    for w in words:
        token = str(w.get("text", "")).strip().strip(".,!?;:—-").lower()
        if token in _FILLER_WORDS:
            continue
        out.append(w)
    return out


def _resolve_palette(style_name: str) -> dict:
    """Map a style preset's style.json colors onto the b-roll Palette so cutaway
    slides color-match the Hyperframes overlays. Falls back gracefully."""
    style_path = STYLES_DIR / style_name / "style.json"
    if not style_path.exists():
        style_path = STYLES_DIR / "xrp-revolution" / "style.json"
    if not style_path.exists():
        return dict(DEFAULT_PALETTE)
    try:
        colors = json.loads(style_path.read_text(encoding="utf-8")).get("colors", {})
    except (json.JSONDecodeError, OSError):
        return dict(DEFAULT_PALETTE)
    return {
        "primary": colors.get("gold", DEFAULT_PALETTE["primary"]),
        "secondary": colors.get("red", DEFAULT_PALETTE["secondary"]),
        "accent": colors.get("green", DEFAULT_PALETTE["accent"]),
        "bg": colors.get("background", DEFAULT_PALETTE["bg"]),
    }


def _vfx_events(
    short_dir: Path, words: Sequence[TranscriptWord], clip_duration: float
) -> list[dict]:
    """Plan the VFX overlay events (glare / zoom-punch / flash) for this short,
    in the prop shape the Remotion VFX layer consumes. Empty if disabled
    or the clip has no saved metadata."""
    cfg = Config()
    if not cfg.vfx_enabled:
        return []
    clip = project_inputs.clip_for(short_dir)
    if not clip:
        return []
    return [e.to_props() for e in plan_vfx_events(clip, words, cfg, clip_duration)]


def _ambient_punches(busy: list[dict], duration: float) -> list[float]:
    """Plan gentle ambient punch-in times in the dead gaps between activity.

    `busy` is every interval where something is already moving (Hyperframes
    overlays, b-roll cutaways, VFX events). We invert it to free gaps and drop a
    punch every ~`every` seconds inside gaps long enough to warrant one, keeping
    a margin from each gap edge so a punch never lands on an overlay entrance.
    Disabled through Config.punch_interrupt_enabled.
    """
    cfg = Config()
    if not cfg.punch_interrupt_enabled or duration <= 0:
        return []

    every = max(4.0, float(cfg.punch_interrupt_every))
    min_gap = float(cfg.punch_interrupt_min_gap)
    margin = float(cfg.punch_interrupt_edge_margin)

    # Merge busy intervals.
    ivs = sorted(
        (
            (max(0.0, float(b["start"])), min(duration, float(b["end"])))
            for b in busy
            if b.get("end", 0) > b.get("start", 0)
        ),
        key=lambda p: p[0],
    )
    merged: list[list[float]] = []
    for a, b in ivs:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])

    # Free gaps = complement of merged busy over [0, duration].
    punches: list[float] = []
    cursor = 0.0
    for a, b in merged + [[duration, duration]]:
        gap_start, gap_end = cursor, a
        cursor = max(cursor, b)
        if gap_end - gap_start < min_gap:
            continue
        # First punch ~one interval in, then every `every` seconds, staying a
        # margin clear of both edges.
        t = gap_start + max(margin, every * 0.6)
        while t <= gap_end - margin:
            punches.append(round(t, 2))
            t += every
    return punches


def _write_props(props: dict) -> Path:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(props, f, ensure_ascii=False)
        return Path(f.name)


def _run_remotion(
    props_file: Path, out_path: Path, short_dir: Path, base_abs: Path, staged_base: Path | None
) -> None:
    try:
        if staged_base is not None:
            shutil.copy2(base_abs, staged_base)
        from shortsmith.config import npx_cmd

        cmd = npx_cmd(
            "remotion",
            "render",
            ENTRY,
            COMPOSITION,
            str(out_path),
            f"--props={props_file}",
            f"--public-dir={short_dir}",
        )
        run_command(cmd, timeout=SOURCE_TIMEOUT_S, tree=True, cwd=REMOTION_DIR, check=True)
    finally:
        props_file.unlink(missing_ok=True)
        if staged_base is not None:
            staged_base.unlink(missing_ok=True)


def _base_path(base_abs: Path, short_dir: Path) -> tuple[str, Path | None]:
    """Base path relative to short_dir, plus the staging copy path if it lies outside."""
    try:
        return base_abs.relative_to(short_dir).as_posix(), None
    except ValueError:
        staged = short_dir / "renders" / f"_base{base_abs.suffix}"
        return staged.relative_to(short_dir).as_posix(), staged


def _finish(
    short_dir: Path, broll: list[dict], sources: str | None, out_path: Path, open_after: bool
) -> None:
    """Write source credits, report the result, and optionally open it."""
    source_slides = [s for s in broll if s.get("source_kind")]
    credits = short_dir / "renders" / "source-credits.json"
    if source_slides or credits.exists() or sources is not None:
        atomic_write(
            credits, json.dumps({"sources": source_slides}, indent=2, ensure_ascii=True) + "\n"
        )
    log.info("Done: %s", out_path)
    if open_after:
        if sys.platform == "win32":
            os.startfile(out_path)
        else:
            webbrowser.open(out_path.as_uri())


def render(
    short_dir: Path,
    *,
    captions: bool,
    platform: str,
    base_mode: str,
    broll_arg: str | None,
    output: str,
    style: str,
    open_after: bool,
    sources: str | None = None,
) -> Path:
    """Render one short; missing base or caption input raises FileNotFoundError."""
    short_dir = short_dir.resolve()
    words_path = short_dir / "assets" / "words.json"
    if captions and not words_path.exists():
        raise FileNotFoundError(
            f"No words.json at {words_path} (use --no-captions to skip captions)"
        )

    base_abs = project_inputs.pick_base(short_dir, base_mode)
    duration = project_inputs.probe_duration(base_abs)

    # Remotion's staticFile() resolves baseVideo relative to --public-dir (the
    # short folder). A kit-level Hyperframes render lives outside it, so stage a
    # copy inside renders/ (named _base.* so it's skipped by hyperframes_renders)
    # and clean it up after the render. The copy happens inside the render's
    # try block so an input error before the render never leaves it behind.
    base_rel, staged_base = _base_path(base_abs, short_dir)

    words = json.loads(words_path.read_text(encoding="utf-8")) if words_path.exists() else []
    words = _drop_fillers(words)
    overlays = project_inputs.overlay_windows(short_dir, duration)
    broll = validate_broll(merge_broll(short_dir, broll_arg, sources), overlays, duration)
    # On a split-stack short the normal logo badge (upper center, sized for a
    # single speaker with headroom) would sit on the top face. The badge moves
    # to the blurred backdrop beside the top square instead; if a preset leaves
    # no room there, badges are dropped and every other slide stays.
    layout = split_stack_layout(short_dir)
    badge_anchor = logo_badge_anchor(layout) if layout else None
    if layout and badge_anchor is None:
        broll = drop_badges(broll)
    clip_band = clip_caption_band(short_dir)
    band = clip_band if clip_band is not None else auto_band(base_abs, platform, captions)
    # Only shrink type for a clip-dictated band (split-stack). Leaving the
    # auto-placed bands on the fixed 96px keeps every existing short unchanged.
    caption_font = fit_caption_font(band) if clip_band else CAPTION_FONT_PX
    palette = _resolve_palette(style)

    vfx_events = _vfx_events(short_dir, words, duration)

    # Ambient punch-ins go in the dead gaps between every other kind of motion.
    busy = (
        [{"start": w["start"], "end": w["end"]} for w in overlays]
        + [{"start": float(s["start"]), "end": float(s["end"])} for s in broll]
        + [{"start": e["t"], "end": e["t"] + e.get("durationMs", 0) / 1000.0} for e in vfx_events]
    )
    ambient_punches = _ambient_punches(busy, duration)

    props = {
        "baseVideo": base_rel,
        "durationInSeconds": duration,
        "fps": FPS,
        "captionsEnabled": captions,
        "words": words,
        "captionBand": band,
        "captionMaxWords": CAPTION_MAX_WORDS,
        "captionFontSize": caption_font,
        "captionFadeSeconds": 0.2,
        "overlayWindows": overlays,
        "broll": broll,
        "palette": palette,
        "vfxEvents": vfx_events,
        "ambientPunches": ambient_punches,
        "speakerLabels": speaker_labels(short_dir),
        "speakerPanels": speaker_panels(short_dir),
    }
    if badge_anchor:
        props["logoBadgeAnchor"] = badge_anchor

    out_path = short_dir / "renders" / output
    out_path.parent.mkdir(parents=True, exist_ok=True)

    props_file = _write_props(props)

    log.info("Rendering %s -> %s", short_dir.name, out_path.name)
    log.info(
        "base=%s (%.1fs)  captions=%s (%s)  overlays=%d  broll=%d  palette=%s  "
        "band=[%.2f,%.2f]  vfx=%d  punches=%d",
        base_rel, duration, "on" if captions else "off", platform, len(overlays), len(broll),
        style, band["top"], band["bottom"], len(vfx_events), len(ambient_punches),
    )

    _run_remotion(props_file, out_path, short_dir, base_abs, staged_base)

    _finish(short_dir, broll, sources, out_path, open_after)
    return out_path


def main() -> None:
    setup_logging()
    ap = argparse.ArgumentParser(
        description="Render a shortsmith short with Remotion (layered on Hyperframes)."
    )
    source_broll.add_source_argument(ap)
    ap.add_argument("short_dir", type=Path, help="Path to a short-NN-<slug> folder")
    ap.add_argument(
        "--no-captions", dest="captions", action="store_false", help="Render without captions"
    )
    ap.add_argument(
        "--platform",
        default="generic",
        choices=sorted(PLATFORM_BANDS),
        help="Caption safe-band preset (default: generic)",
    )
    ap.add_argument(
        "--base",
        dest="base_mode",
        default="auto",
        choices=["auto", "hyperframes", "final", "sfx", "clip"],
        help="Base video (default: auto -> sfx>hyperframes>clip; "
        "'hyperframes' = newest Hyperframes render, project or kit-level)",
    )
    ap.add_argument(
        "--broll", default=None, help="Manual b-roll slide list JSON (default: <short>/broll.json)"
    )
    ap.add_argument(
        "--style",
        default=os.environ.get("SHORTSMITH_STYLE", "xrp-revolution"),
        help="Style preset whose palette colors the b-roll (default: $SHORTSMITH_STYLE or xrp-revolution)",
    )
    ap.add_argument("--output", default="final_remotion.mp4", help="Output filename in renders/")
    ap.add_argument("--open", action="store_true", help="Open the result when done")
    args = ap.parse_args()
    try:
        render(
            args.short_dir,
            captions=args.captions,
            platform=args.platform,
            base_mode=args.base_mode,
            broll_arg=args.broll,
            output=args.output,
            style=args.style,
            open_after=args.open,
            sources=args.sources,
        )
    except (LayoutPresetError, BrollSpecError, FileNotFoundError) as e:
        sys.exit(str(e))
