"""Apply B-roll and captions, with render freshness and per-run counts."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from shortsmith._logging import setup_logging

from . import gen_broll, project_inputs, render_remotion, render_stamp, source_broll

log = logging.getLogger(__name__)


@dataclass
class RenderStats:
    """Counts owned by one command or finalize run."""

    rendered: int = 0
    current: int = 0
    legacy_skipped: int = 0
    broll_failures: int = 0


def _captions_enabled(project_dir: Path, captions: bool) -> bool:
    """Per-clip caption opt-out: a clip with "captions": false in _clips.json
    keeps the source's own (e.g. burned-in) captions and skips shortsmith's
    caption layer. Anything else defaults to captions on."""
    clip = project_inputs.clip_for(project_dir)
    if clip is not None and clip.get("captions") is False:
        if captions:
            log.info("%s: captions off (clip opted out, keeping source captions)", project_dir.name)
        return False
    return captions


def _skip_if_fresh(
    project_dir: Path,
    base: Path,
    out_path: Path,
    stamp: Callable[[], render_stamp.ComputedStamp],
    enabled: frozenset[str],
    sources: str | None,
    stats: RenderStats,
) -> Path | None:
    """Return out_path when the existing render is current (counted in stats)."""
    prior = render_stamp.read_stamp(project_dir)
    current = stamp()
    if prior is None and not render_stamp.has_stamp(project_dir):
        source_override = (
            sources is not None or bool(enabled) or (project_dir / "broll.sources.json").exists()
        )
        if not source_override and out_path.stat().st_mtime >= base.stat().st_mtime:
            stats.legacy_skipped += 1
            log.info(
                "skip %s: rendered before render stamps existed "
                "and newer than its base (--force to rebuild)",
                project_dir.name,
            )
            return out_path
        return None
    if render_stamp.is_current(project_dir, current, out_path):
        stats.current += 1
        log.info("skip %s: final_remotion.mp4 is current", project_dir.name)
        return out_path
    log.info(
        "%s: changed since the last render: %s",
        project_dir.name,
        ", ".join(render_stamp.changed_inputs(prior, current)),
    )
    return None


def _generate_broll(
    project_dir: Path, enabled: frozenset[str], sources: str | None, stats: RenderStats
) -> bool:
    """(Re)generate the heuristic b-roll. A failure does not block the captioned
    render, which still adds value on its own, but it is counted and shouted:
    the render then uses the previous broll.auto.json, if any. Returns whether
    generation completed."""
    try:
        generated = gen_broll.generate(
            project_dir, heuristic=True, cap=6, dry_run=False, sources=sources
        )
        if enabled and generated is None:
            source_broll.record_no_free_gaps(project_dir)
    except SystemExit as e:
        detail = str(e)
    except Exception as e:  # noqa: BLE001 - counted, not fatal
        detail = repr(e)
    else:
        return True
    stats.broll_failures += 1
    log.error(
        "!! b-roll generation FAILED for %s: %s "
        "(rendering with the previous broll.auto.json, if any)",
        project_dir.name,
        detail,
    )
    return False


def _record_stamp(
    project_dir: Path, stamp: Callable[[], render_stamp.ComputedStamp], *, drop: bool
) -> None:
    if drop:
        render_stamp.stamp_path(project_dir).unlink(missing_ok=True)
    else:
        render_stamp.write_stamp(project_dir, stamp())


def apply_remotion(
    project_dir: Path,
    *,
    style: str = "xrp-revolution",
    platform: str = "generic",
    captions: bool = True,
    broll: bool = True,
    force: bool = False,
    sources: str | None = None,
    stats: RenderStats | None = None,
) -> Path | None:
    """Render renders/final_remotion.mp4 for one short. Returns its path, or
    None if there's no Hyperframes base render to layer onto."""
    stats = stats or RenderStats()
    project_dir = Path(project_dir).resolve()
    enabled = source_broll.enabled_sources(project_dir, sources)

    hf = project_inputs.hyperframes_renders(project_dir)
    if not hf:
        log.info("skip %s: no Hyperframes base render yet", project_dir.name)
        return None
    base = hf[-1]

    out_path = project_dir / "renders" / "final_remotion.mp4"
    has_words = (project_dir / "assets" / "words.json").exists()

    captions = _captions_enabled(project_dir, captions) and has_words

    def stamp() -> render_stamp.ComputedStamp:
        return render_stamp.compute_stamp(
            project_dir,
            base=base,
            style=style,
            platform=platform,
            captions=captions,
            sources=sources,
        )

    # Up to date means: rendered from exactly these inputs (render_stamp). A
    # short rendered before stamps existed keeps the old rule, newer than its
    # base render, so an unscoped finalize does not rebuild the whole library
    # unasked; --force rebuilds it. A short whose stamp file is there but
    # unreadable is NOT legacy: it was stamped once, so it re-renders rather
    # than falling back to the weaker mtime rule.
    use_broll = broll and has_words
    retry_sources = use_broll and source_broll.should_retry(project_dir, enabled)
    if not (force or retry_sources) and out_path.exists():
        skipped = _skip_if_fresh(project_dir, base, out_path, stamp, enabled, sources, stats)
        if skipped is not None:
            return skipped

    broll_complete = True
    if use_broll:
        broll_complete = _generate_broll(project_dir, enabled, sources, stats)

    out = render_remotion.render(
        project_dir,
        captions=captions,
        platform=platform,
        base_mode="hyperframes",
        broll_arg=None,
        output="final_remotion.mp4",
        style=style,
        open_after=False,
        sources=sources,
    )
    # Stamped after b-roll generation so the photo state it records is the one
    # the render used (a photo fetched during generation is part of it).
    _record_stamp(project_dir, stamp, drop=bool(enabled) and not broll_complete)
    stats.rendered += 1
    return out


def main() -> None:
    setup_logging()
    ap = argparse.ArgumentParser(
        description="Apply Remotion captions + auto b-roll to a short (-> final_remotion.mp4)."
    )
    source_broll.add_source_argument(ap)
    ap.add_argument("short_dir", type=Path, help="Path to a short-NN-<slug> folder")
    ap.add_argument(
        "--style", default="xrp-revolution", help="Style preset whose palette colors the b-roll"
    )
    ap.add_argument(
        "--platform",
        default="generic",
        help="Caption safe-band preset (tiktok|instagram|youtube|generic)",
    )
    ap.add_argument(
        "--no-captions", dest="captions", action="store_false", help="Render without word captions"
    )
    ap.add_argument(
        "--no-broll",
        dest="broll",
        action="store_false",
        help="Don't regenerate b-roll (use existing broll.auto.json)",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="Re-render even if final_remotion.mp4 is already up to date",
    )
    args = ap.parse_args()
    try:
        apply_remotion(
            args.short_dir,
            style=args.style,
            platform=args.platform,
            captions=args.captions,
            broll=args.broll,
            force=args.force,
            sources=args.sources,
            stats=RenderStats(),
        )
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from exc
