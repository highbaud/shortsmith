"""Final-version pass: layer Remotion (captions + auto b-roll) onto every short,
apply approved SFX, then consolidate all finals + captions into one flat folder.

Run AFTER scripts/reprocess_all.py has fully finished (so every short has its
final, new-pipeline Hyperframes render). Idempotent + re-runnable.

  Phase 0: for every scaffolded short with a Hyperframes base render, regenerate
           heuristic b-roll and render captions + b-roll on top
           -> <project>/renders/final_remotion.mp4. Skips shorts already up to
           date and shorts with no base render yet.
  Phase 1: for every work dir with clips.json + cut_manifests.json, locate each
           short's SFX base (prefers final_remotion.mp4, else newest render),
           mix in SFX -> <project>/renders/final_sfx.mp4.
  Phase 2: copy every final_sfx.mp4 (+ matching caption.txt) into
           <kit>/renders/_all/<source-slug>__<short-slug>.(mp4|txt).

Usage:
    uv run python scripts/finalize.py
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from shortsmith import sfx
from shortsmith._media import probe_duration as _probe_duration
from shortsmith._process import CLIP_TIMEOUT_S, resolve_executable, run_command
from shortsmith.config import REPO_ROOT, Config
from shortsmith.records import ClipSpec

from . import finalize_exports
from .add_sfx import load_optional_manifest_words, load_sfx_state

log = logging.getLogger("finalize")

SHORTSMITH_ROOT = REPO_ROOT


def _clear_remotion_cache() -> None:
    """Delete Remotion's webpack bundle + asset caches so the first render of the
    run recompiles remotion/src from scratch.

    Remotion reuses a persistent compiled bundle in %TEMP%/remotion-* and
    remotion/node_modules/.cache. It honors fresh inputProps every render but can
    silently keep STALE compiled .tsx — so a caption/transition code change won't
    take effect until the cache is cleared. Clearing once up front means every
    short in this run renders with the current code. (See PROJECT_STATE bundle
    gotcha — this cost ~5 renders to diagnose.)
    """
    removed = 0
    for d in Path(tempfile.gettempdir()).glob("remotion-*"):
        shutil.rmtree(d, ignore_errors=True)
        removed += 1
    cache = SHORTSMITH_ROOT / "remotion" / "node_modules" / ".cache"
    if cache.exists():
        shutil.rmtree(cache, ignore_errors=True)
        removed += 1
    log.info("Cleared %d Remotion cache dir(s) so captions/transitions recompile fresh", removed)


def _disk_guard(min_warn_gb: float = 20.0, min_abort_gb: float = 5.0) -> None:
    """Refuse to start a full finalize run when the renders drive is nearly full.
    Re-renders + freeze re-encodes + _all/ copies need headroom; running out
    mid-batch leaves a half-finished mess. Abort < min_abort_gb, warn < min_warn_gb."""
    finalize_exports.KIT_RENDERS.mkdir(parents=True, exist_ok=True)
    free_gb = shutil.disk_usage(finalize_exports.KIT_RENDERS).free / 2 ** 30
    if free_gb < min_abort_gb:
        log.error("Only %.1f GB free on the renders drive (need >= %.0f GB). "
                  "Free space / run cleanup, then retry.", free_gb, min_abort_gb)
        sys.exit(1)
    if free_gb < min_warn_gb:
        log.warning("Low disk: %.1f GB free (< %.0f GB) — finalize may run tight.",
                    free_gb, min_warn_gb)
    else:
        log.info("Disk OK: %.1f GB free on the renders drive.", free_gb)


def phase0_remotion(style: str, force: bool = False,
                    slugs: set[str] | None = None, sources: str | None = None) -> int:
    """Layer Remotion captions + auto b-roll onto every scaffolded short.

    When `slugs` is given, only source folders whose name is in the set are
    processed — so a partial/interrupted global run can be finished (or a single
    batch re-rendered) without re-touching the whole library.
    """
    from shortsmith.rendering import apply_remotion as ar

    _clear_remotion_cache()  # once per run, before the first render bundles
    stats = ar.RenderStats()
    from shortsmith.rendering import source_broll

    applied = skipped = 0
    source_failures = []
    render_failures = []
    for _src_dir, proj in finalize_exports.scoped_projects(slugs):
        controlled = (sources is not None or (proj / source_broll.MANIFEST).exists()
                      or bool(os.environ.get("SHORTSMITH_BROLL_SOURCES", "").strip()))
        try:
            out = ar.apply_remotion(proj, style=style, force=force, sources=sources, stats=stats)
        except Exception as e:  # noqa: BLE001 - finish the other shorts, then fail the phase
            log.error("  Remotion failed for %s: %s", proj.name, e)
            render_failures.append(proj.name)
            continue
        if out:
            applied += 1
            if applied % 25 == 0:
                log.info("  Remotion applied to %d shorts so far...", applied)
        else:
            skipped += 1
            if controlled:
                source_failures.append(proj.name)
    log.info("Phase 0 done: rendered=%d current=%d legacy(untouched)=%d skipped(no base)=%d "
             "b-roll failures=%d", stats.rendered, stats.current,
             stats.legacy_skipped, skipped, stats.broll_failures)
    if stats.legacy_skipped:
        log.info("  %d short(s) predate render stamps and were left as they are; "
                 "pass --force-remotion to rebuild them with the current code.",
                 stats.legacy_skipped)
    if stats.broll_failures:
        log.warning("  %d short(s) rendered with a stale or empty b-roll list because "
                    "generation failed; see the '!!' lines above.", stats.broll_failures)
    if source_failures:
        raise RuntimeError("Source settings could not be applied to: "
                           + ", ".join(source_failures)
                           + ". Old videos were not copied to the final folder.")
    if render_failures:
        raise RuntimeError("Remotion render failed for: " + ", ".join(render_failures)
                           + ". SFX and consolidation did not run.")
    return applied


def _sfx_work_dirs(slugs: set[str] | None) -> Iterator[Path]:
    """Work dirs in scope that have picks or cut manifests, in name order."""
    for wd in sorted(finalize_exports.WORK_ROOT.iterdir()):
        if not wd.is_dir():
            continue
        if slugs is not None and wd.name not in slugs:
            continue
        cp, cm = wd / "clips.json", wd / "cut_manifests.json"
        if any(p.exists() or p.is_symlink() for p in (cp, cm)):
            yield wd


def _mix_clip_sfx(cfg: Config, sfx_map: dict[str, list[Path]], work_name: str, clip: ClipSpec,
                  words_path: str | None, found: tuple[Path, Path]
                  ) -> Literal["ok", "failed", "state_error"]:
    """Mix SFX into one short. On failure, hold its export and say which kind."""
    proj, final = found
    try:
        words = load_optional_manifest_words(words_path)
    except (OSError, ValueError) as exc:
        log.error("Cannot load words for %s/short-%02d from %s: %s",
                  work_name, clip["rank"], words_path, exc)
        finalize_exports.hold_project_export(work_name, proj.name)
        return "state_error"
    try:
        dur = _probe_duration(final)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        # A guessed 0.0 would stack every SFX on frame 1, so hold the export.
        log.error("Cannot read the duration of %s: %s", final, exc)
        finalize_exports.hold_project_export(work_name, proj.name)
        return "failed"
    events = sfx.plan_events(clip, words, sfx_map, cfg, dur)
    rdir = proj / "renders"
    rdir.mkdir(parents=True, exist_ok=True)
    tmp, out = rdir / "_sfx_tmp.mp4", rdir / "final_sfx.mp4"
    try:
        mixed = sfx.apply_sfx(final, events, sfx_map, tmp, cfg)
        if mixed:
            tmp.replace(out)
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("  SFX failed for %s: %s", proj.name, exc)
        mixed = False
    if mixed:
        return "ok"
    finalize_exports.hold_project_export(work_name, proj.name)
    tmp.unlink(missing_ok=True)
    return "failed"


def phase1_sfx(cfg: Config, sfx_map: dict[str, list[Path]], slugs: set[str] | None = None) -> int:
    applied = skipped = 0
    errors: dict[str, list[str]] = {"failed": [], "state_error": []}
    for wd in _sfx_work_dirs(slugs):
        try:
            clips, wbyrank = load_sfx_state(wd)
        except (OSError, ValueError) as exc:
            log.error("Cannot load SFX state for %s: %s", wd, exc)
            errors["state_error"].append(wd.name)
            continue
        if not clips:
            continue
        for clip in clips:
            fr = finalize_exports.find_current_finalization_render(wd.name, clip["rank"])
            if not fr:
                skipped += 1
                continue
            result = _mix_clip_sfx(cfg, sfx_map, wd.name, clip, wbyrank.get(clip["rank"]), fr)
            if result == "ok":
                applied += 1
            else:
                errors[result].append(f"{wd.name}/{fr[0].name}")
        if applied and applied % 50 == 0:
            log.info("  SFX applied to %d shorts so far...", applied)
    log.info("Phase 1 done: SFX applied=%d, skipped(no render)=%d", applied, skipped)
    messages = []
    if errors["state_error"]:
        messages.append("SFX state failed for: " + ", ".join(errors["state_error"])
                        + ". Fix the project state and retry.")
    if errors["failed"]:
        messages.append("SFX failed for: " + ", ".join(errors["failed"])
                        + ". Previous exports were held; retry or use --skip-sfx.")
    if messages:
        raise RuntimeError(" ".join(messages))
    return applied


def _qa_streams(p: Path) -> tuple[bool, int, int]:
    """Quick QA probe: (has_audio, width, height). Cheap ffprobe, ~50ms."""
    try:
        out = run_command(
            [resolve_executable("ffprobe"), "-v", "error", "-show_entries",
             "stream=codec_type,width,height", "-of", "json", str(p)],
            timeout=CLIP_TIMEOUT_S, check=True, capture_output=True, text=True,
            encoding="utf-8")
        streams = json.loads(out.stdout).get("streams", [])
        has_audio = any(s.get("codec_type") == "audio" for s in streams)
        vid: dict = next((s for s in streams if s.get("codec_type") == "video"), {})
        return has_audio, int(vid.get("width", 0) or 0), int(vid.get("height", 0) or 0)
    # Any probe failure must hold the export, not stop the run.
    except Exception as exc:  # noqa: BLE001
        log.warning("  QA probe failed for %s: %s", p.name, exc)
        return False, 0, 0


def _existing_deliverable(proj: Path, sfx_mp4: Path, allow_unmixed: bool) -> Path | None:
    """`sfx_mp4` if it exists, else (with --skip-sfx) the best render, else None."""
    if sfx_mp4.exists():
        return sfx_mp4
    if not allow_unmixed:
        return None
    fallback = finalize_exports.best_render(proj)
    if fallback is None:
        return None
    log.info("  %s: no final_sfx.mp4; consolidating %s",
             proj.name, fallback.name)
    return fallback


def _export_deliverable(proj: Path, deliverable: Path, base: str) -> bool:
    """Copy one short (+ caption, credits) into _all; False if it fails QA."""
    # QA: a deliverable must have audio and be a 1080x1920 vertical video.
    has_audio, w, h = _qa_streams(deliverable)
    if not has_audio or (w, h) != (1080, 1920):
        log.error("  QA FAIL %s: has_audio=%s dims=%dx%d (not exported)",
                    base, has_audio, w, h)
        return False
    shutil.copy(deliverable, finalize_exports.ALL_DIR / f"{base}.mp4")
    cap = proj / "caption.txt"
    if cap.exists():
        shutil.copy(cap, finalize_exports.ALL_DIR / f"{base}.txt")
    credits = proj / "renders" / "source-credits.json"
    if credits.is_file():
        shutil.copy(credits, finalize_exports.ALL_DIR / f"{base}.sources.json")
    return True


def phase2_consolidate(slugs: set[str] | None = None,
                       allow_unmixed: bool = False, sources: str | None = None) -> int:
    """Copy every deliverable into _all/.

    `allow_unmixed` is what --skip-sfx promises: with no SFX phase there is no
    final_sfx.mp4 to find, so consolidate the best render the short does have
    (final_remotion.mp4, else its newest base render). Without it a --skip-sfx
    run consolidated nothing and still reported success.
    """
    finalize_exports.ALL_DIR.mkdir(parents=True, exist_ok=True)
    copied = 0
    bad = []
    stale = []
    for src_dir, proj in finalize_exports.scoped_projects(slugs):
        sfx_mp4 = proj / "renders" / "final_sfx.mp4"
        current = finalize_exports.best_render(proj)
        if allow_unmixed and current is not None:
            sfx_mp4 = current
        elif (current is not None and sfx_mp4.exists()
              and sfx_mp4.stat().st_mtime_ns < current.stat().st_mtime_ns):
            stale.append(proj.name)
            finalize_exports.hold_project_export(src_dir.name, proj.name)
            continue
        deliverable = _existing_deliverable(proj, sfx_mp4, allow_unmixed)
        if deliverable is None:
            continue
        base = f"{src_dir.name}__{proj.name}"
        if not _export_deliverable(proj, deliverable, base):
            bad.append(base)
            finalize_exports.hold_project_export(src_dir.name, proj.name)
            continue
        copied += 1
    log.info("Phase 2 done: consolidated %d shorts -> %s (%d failed QA)",
             copied, finalize_exports.ALL_DIR, len(bad))
    failures = []
    if stale:
        failures.append("The sound-effect video is stale for: " + ", ".join(stale)
                        + ". Re-run, or use --skip-sfx.")
    if bad:
        failures.append("QA failed for: " + ", ".join(bad)
                        + ". Fix the audio/frame size before exporting.")
    if failures:
        raise RuntimeError(" ".join(failures) + " Previous exports were held.")
    return copied


def _parse_args() -> argparse.Namespace:
    from shortsmith.rendering import source_broll
    ap = argparse.ArgumentParser(
        description="Final-version pass: Remotion -> SFX -> consolidate."
    )
    source_broll.add_source_argument(ap)
    ap.add_argument(
        "--skip-remotion", action="store_true",
        help="Skip Phase 0 (captions + b-roll). Use when Remotion / Node / "
             "network isn't available; SFX falls back to the Hyperframes base render.",
    )
    ap.add_argument(
        "--skip-sfx", action="store_true",
        help="Skip Phase 1 (SFX overlay). Consolidate the best available render "
             "(final_remotion.mp4 or final.mp4) directly.",
    )
    ap.add_argument(
        "--offline", action="store_true",
        help="Force Phase 0 (if not skipped) to use the on-disk b-roll fetch cache only; "
             "no live HTTP to Wikidata / Commons / Simple Icons.",
    )
    ap.add_argument(
        "--force-remotion", action="store_true",
        help="Re-render every short's captions/b-roll even if final_remotion.mp4 looks "
             "up to date. Use after changing Remotion/caption code without re-rendering "
             "the Hyperframes base (the bundle cache is always cleared regardless).",
    )
    ap.add_argument(
        "--slug", action="append", metavar="SOURCE_SLUG", default=None,
        help="Scope this finalize to one source-slug folder under auto-shorts/ "
             "(repeatable). Use to finish a partial/interrupted run or re-finalize a "
             "single batch without re-touching the whole library. Omit for all.",
    )
    args = ap.parse_args()
    if args.sources is not None:
        try:
            source_broll.parse_sources(args.sources)
        except ValueError as e:
            ap.error(str(e))
        if args.skip_remotion:
            ap.error("--sources needs the Remotion phase; remove --skip-remotion")
    return args


def _load_sfx_map(skip_sfx: bool) -> dict[str, list[Path]] | None:
    """The SFX pack ({} under --skip-sfx), or None when it is required but missing."""
    sfx_map = sfx.load_sfx_map() if not skip_sfx else {}
    if not skip_sfx and not sfx_map:
        log.error("No SFX pack found. Run scripts/build_sfx_pack.py first, "
                  "or pass --skip-sfx to consolidate the Hyperframes render directly.")
        return None
    if sfx_map:
        log.info("SFX slots: %s",
                 ", ".join(f"{k}x{len(v)}" for k, v in sorted(sfx_map.items())))
    return sfx_map


def _run_phases(args: argparse.Namespace, cfg: Config, sfx_map: dict[str, list[Path]],
                slugs: set[str] | None) -> int:
    """Run the phases in order and return how many shorts were consolidated."""
    style = os.environ.get("SHORTSMITH_STYLE", "xrp-revolution")
    if args.skip_remotion:
        log.info("Phase 0 skipped (--skip-remotion). "
                 "SFX/consolidate will use Hyperframes base renders.")
    else:
        phase0_remotion(style, force=args.force_remotion, slugs=slugs, sources=args.sources)

    if args.skip_sfx:
        log.info("Phase 1 skipped (--skip-sfx). Going straight to consolidation.")
    else:
        phase1_sfx(cfg, sfx_map, slugs=slugs)

    return phase2_consolidate(slugs=slugs, allow_unmixed=args.skip_sfx, sources=args.sources)


def main() -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
                        datefmt="%H:%M:%S")
    args = _parse_args()
    slugs = set(args.slug) if args.slug else None
    if slugs:
        log.info("Scoped finalize to slugs: %s", ", ".join(sorted(slugs)))

    _disk_guard()

    if args.offline:
        os.environ["SHORTSMITH_BROLL_OFFLINE"] = "1"

    cfg = Config()
    sfx_map = _load_sfx_map(args.skip_sfx)
    if sfx_map is None:
        return 1

    try:
        n = _run_phases(args, cfg, sfx_map, slugs)
    except (OSError, RuntimeError, ValueError) as e:
        log.error("%s", e)
        return 1
    log.info("FINALIZE COMPLETE. %d shorts consolidated to %s", n, finalize_exports.ALL_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
