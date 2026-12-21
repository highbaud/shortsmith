"""Step 3: Cut clips with physical segment reorder and safe-boundary snapping.

For each clip:
1. Snap each cut point to the nearest sentence-end / breath-silence boundary.
2. ffmpeg-cut each (snapped) segment with re-encode for frame-accurate cuts.
3. Concatenate segments with xfade crossfade at each seam.
4. Emit cut_manifest.json with the post-snap segments.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from ._files import atomic_write
from ._media import probe_duration
from ._process import CLIP_TIMEOUT_S, SOURCE_TIMEOUT_S, resolve_executable, run_command
from .clean_clips import plan_cleaning
from .config import Config
from .records import ClipManifest, ClipSpec, Segment, TranscriptWord
from .story_review import approval
from .word_pauses import PAUSE_MIN_S

log = logging.getLogger(__name__)

PUNCTUATION_END = {".", "!", "?", '."', '!"', '?"', '.”', '!”', '?”'}


def cut_all(
    clips: list[ClipSpec],
    words: list[TranscriptWord],
    source_video: Path,
    work_dir: Path,
    cfg: Config,
) -> list[ClipManifest]:
    """Cut every clip from `clips` to `work_dir/raw/short-NN.mp4`. Return manifests."""
    raw_dir = work_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    manifests: list[ClipManifest] = []
    for clip in clips:
        manifest = cut_one(clip, words, source_video, raw_dir, cfg)
        manifests.append(manifest)

    atomic_write(work_dir / "cut_manifests.json",
                 json.dumps(manifests, indent=2, ensure_ascii=False))
    return manifests


def cut_one(
    clip: ClipSpec,
    words: list[TranscriptWord],
    source_video: Path,
    raw_dir: Path,
    cfg: Config,
) -> ClipManifest:
    """Cut one clip — snap boundaries, ffmpeg-cut each segment, xfade-concat."""
    rank = clip["rank"]
    requested = clip["segments"]
    snapped = plan_segments(clip, words, cfg)
    review = clip.get("story_review")
    if cfg.story_check and review is not None and not approval.matches_approval(
        review, words, snapped, plan_cleaning(words, snapped, cfg)["retained_segments"],
        cfg.seam_xfade_seconds,
    ):
        raise ValueError(
            f"Clip {rank}: cuts differ from the approved story review. "
            "Run again with --from-step 3 --story-check."
        )

    out_path = raw_dir / f"short-{rank:02d}.mp4"
    seg_paths = _ffmpeg_cut_segments(source_video, snapped, raw_dir, rank)
    segment_durations = [probe_duration(path) for path in seg_paths]
    if cfg.story_check and review is not None and (
        review.get("retained_speech_digest") != approval.retained_speech_digest(
            words, plan_cleaning(words, snapped, cfg,
                                 segment_durations=segment_durations)["retained_segments"]
        )
    ):
        raise ValueError(
            f"Clip {rank}: measured cuts differ from the approved story review. "
            "Run again with --from-step 3 --story-check."
        )
    _ffmpeg_concat_with_xfade(seg_paths, out_path, cfg.seam_xfade_seconds,
                              durations=segment_durations)
    duration = probe_duration(out_path)

    # Clean up segment intermediates
    for p in seg_paths:
        try:
            p.unlink()
        except OSError:
            pass

    manifest: ClipManifest = {
        "rank": rank,
        "slug": clip["slug"],
        "requested_segments": requested,
        "snapped_segments": snapped,
        "raw_path": str(out_path),
        "duration": duration,
        "segment_durations": segment_durations,
        "seam_xfade_seconds": cfg.seam_xfade_seconds,
    }
    if cfg.story_check and review is not None:
        manifest["story_review"] = {**review, "cut_segment_durations": list(segment_durations)}
    return manifest


def plan_segments(clip: ClipSpec, words: list[TranscriptWord], cfg: Config) -> list[Segment]:
    """Plan the existing boundary snaps without cutting media."""
    snapped: list[Segment] = []
    for s_start, s_end in clip.get("segments") or [[clip["start"], clip["end"]]]:
        new_start = _snap_boundary(s_start, words, cfg, prefer_after=False)
        new_end = _snap_boundary(s_end, words, cfg, prefer_after=True)
        if new_end is None or new_start is None or new_end - new_start < 0.5:
            log.warning("Clip %s: dropping segment (%.2f, %.2f): no safe boundary",
                        clip.get("rank", "unranked"), s_start, s_end)
            continue
        snapped.append([new_start, new_end])

    if not snapped:
        log.warning("Clip %s: all segments failed boundary snap; falling back to raw start/end",
                    clip.get("rank", "unranked"))
        snapped = [[clip["start"], clip["end"]]]
    if cfg.story_check:
        approval.require_safe_boundaries(words, snapped)
    else:
        approval.require_valid_timing(words, snapped)
    return snapped


def _snap_boundary(
    t: float,
    words: list[TranscriptWord],
    cfg: Config,
    *,
    prefer_after: bool,
) -> float | None:
    """Snap a requested cut point to a word-gap boundary.

    The returned time is a gap or shared edge between words, or a recording
    edge. With story checking on, the planner also refuses cuts that cross
    overlapping word spans.

    `prefer_after` matters for end-of-clip snaps: we want to EXTEND forward
    to find a clean sentence end rather than chop a thought short. So when
    `prefer_after=True`:
      - Forward search window is 3× wider than backward at tier 0/1 (sentence
        end / breath). We'll happily extend a clip up to ~1.8s to land on a
        real sentence end, but only retreat 0.6s.
      - Backward candidates get a distance penalty so forward sentence-ends
        beat them when ranking.

    Tiered preference:
      Tier 0 — sentence-end punctuation + ≥min_silence gap
      Tier 1 — ≥breath_silence gap (any)
      Tier 2 — a pause (gap ≥ word_pauses.PAUSE_MIN_S), within ±(snap_window × 2.5)
      Tier 3 — any word gap, within ±(snap_window × 2.5)
      Tier 4 — a pause, within ±(snap_window × 5.0)
      Tier 5 — any word gap, within ±(snap_window × 5.0) — last resort

    A shorter or zero gap is a shared word edge in running speech, so a
    measured pause wins over it within the same window.
    """
    if not words:
        return t

    # The recording's speech edges are safe cuts too. Internal gaps cannot
    # preserve the first/last word when a requested boundary touches that word.
    if not prefer_after and t < float(words[0]["end"]):
        return min(t, float(words[0]["start"]))
    if prefer_after and t > float(words[-1]["start"]):
        return max(t, float(words[-1]["end"]))
    if len(words) == 1:
        return t

    candidates = _gap_candidates(t, words, cfg, prefer_after=prefer_after)
    if not candidates:
        # Absolute last resort: closest word boundary anywhere. Better to
        # extend the clip by several seconds than land inside a word.
        return _closest_gap(t, words)
    candidates.sort(key=lambda c: (c[0], c[1]))
    return candidates[0][2]


_SnapWindows = tuple[float, float, float]


def _snap_windows(base: float, *, prefer_after: bool) -> tuple[_SnapWindows, _SnapWindows]:
    """Return the (forward, backward) search windows for tiers 0-1, 2-3, 4-5."""
    if prefer_after:
        # Asymmetric windows when snapping the END of a clip: ~1.8s forward
        # to find a sentence end, 0.6s backward only, wider fallbacks after.
        return (base * 3.0, base * 5.0, base * 8.0), (base, base * 2.5, base * 5.0)
    same = (base, base * 2.5, base * 5.0)
    return same, same


def _gap_tier(
    prev: TranscriptWord, gap: float, dist: float, windows: _SnapWindows, cfg: Config,
) -> int | None:
    """Rank one word gap (0 best), or None when it is outside every window."""
    w0, w1, w2 = windows
    prev_text = (prev.get("text") or prev.get("word") or "").strip()
    ends_with_punct = any(prev_text.endswith(p) for p in PUNCTUATION_END)

    if ends_with_punct and gap >= cfg.boundary_min_silence and dist <= w0:
        return 0
    if gap >= cfg.boundary_breath_silence and dist <= w0:
        return 1
    if dist <= w1:
        return 2 if gap >= PAUSE_MIN_S else 3
    if dist <= w2:
        return 4 if gap >= PAUSE_MIN_S else 5
    return None


def _gap_candidates(
    t: float,
    words: list[TranscriptWord],
    cfg: Config,
    *,
    prefer_after: bool,
) -> list[tuple[int, float, float]]:
    """Return (tier, sort_key, boundary) for each usable gap near `t`."""
    fwd_windows, bwd_windows = _snap_windows(cfg.boundary_snap_window, prefer_after=prefer_after)
    candidates: list[tuple[int, float, float]] = []
    for i in range(len(words) - 1):
        prev = words[i]
        prev_end = float(prev["end"])
        next_start = float(words[i + 1]["start"])
        gap = next_start - prev_end
        if gap < 0:
            continue

        boundary = (prev_end + next_start) / 2.0
        delta = boundary - t
        dist = abs(delta)
        is_forward = delta >= 0
        tier = _gap_tier(prev, gap, dist, fwd_windows if is_forward else bwd_windows, cfg)
        if tier is None:
            continue

        # Directional bias when prefer_after: forward candidates rank as if
        # they were 30% closer, backward 30% further. Sentence-end forward
        # always beats word-gap backward.
        if not prefer_after:
            sort_key = dist
        elif is_forward:
            sort_key = dist * 0.7
        else:
            sort_key = dist * 1.3
        candidates.append((tier, sort_key, boundary))
    return candidates


def _closest_gap(t: float, words: list[TranscriptWord]) -> float | None:
    """Return the non-overlapping word gap midpoint closest to `t`, if any."""
    gaps = []
    for i in range(len(words) - 1):
        prev_end = float(words[i]["end"])
        next_start = float(words[i + 1]["start"])
        if next_start >= prev_end:
            gaps.append((abs((prev_end + next_start) / 2.0 - t), (prev_end + next_start) / 2.0))
    if gaps:
        gaps.sort(key=lambda g: g[0])
        return gaps[0][1]
    return None


def _ffmpeg_cut_segments(
    source: Path,
    segments: list[Segment],
    raw_dir: Path,
    rank: int,
) -> list[Path]:
    """Re-encode each segment to a separate mp4. Returns the list of segment paths."""
    seg_paths = []
    for i, (start, end) in enumerate(segments):
        out = raw_dir / f"short-{rank:02d}_seg-{i:02d}.mp4"
        # Use -ss before -i for speed (keyframe seek), then -ss again after -i for accuracy
        # — combined with re-encode for frame-accuracy.
        cmd = [
            resolve_executable("ffmpeg"), "-y",
            "-ss", f"{start:.3f}",
            "-to", f"{end:.3f}",
            "-i", str(source),
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",
            "-g", "30", "-keyint_min", "30",  # keyframe every second — Hyperframes seeks better
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            str(out),
        ]
        log.debug("ffmpeg cut: %s -> %s (%.2f-%.2fs)", source.name, out.name, start, end)
        run_command(cmd, timeout=SOURCE_TIMEOUT_S, check=True, capture_output=True)
        seg_paths.append(out)
    return seg_paths


def _ffmpeg_concat_with_xfade(
    seg_paths: list[Path],
    out_path: Path,
    xfade: float,
    *,
    durations: list[float] | None = None,
) -> None:
    """Concat segments with xfade crossfade at each seam."""
    if len(seg_paths) == 1:
        # Simple copy / passthrough — but we need to re-encode to ensure faststart
        cmd = [
            resolve_executable("ffmpeg"), "-y",
            "-i", str(seg_paths[0]),
            "-c", "copy",
            "-movflags", "+faststart",
            str(out_path),
        ]
        run_command(cmd, timeout=CLIP_TIMEOUT_S, check=True, capture_output=True)
        return

    # Build complex xfade filter chain.
    # First we need each segment's duration.
    if durations is None:
        durations = [probe_duration(p) for p in seg_paths]

    inputs: list[str] = []
    for p in seg_paths:
        inputs += ["-i", str(p)]

    # AAC decoding includes end padding, and video/audio stream lengths can
    # differ by a frame. Normalize audio to the same measured segment duration
    # used for video seam offsets and word mapping, rather than accumulating
    # codec padding at every acrossfade.
    filter_parts = [
        f"[{index}:a]apad,atrim=duration={duration:.6f},asetpts=PTS-STARTPTS[audio{index}]"
        for index, duration in enumerate(durations)
    ]
    last_v = "[0:v]"
    last_a = "[audio0]"
    offset = durations[0] - xfade

    for i in range(1, len(seg_paths)):
        out_v = f"[v{i}]"
        out_a = f"[a{i}]"
        filter_parts.append(
            f"{last_v}[{i}:v]xfade=transition=fade:duration={xfade}:offset={offset:.3f}{out_v}"
        )
        filter_parts.append(
            f"{last_a}[audio{i}]acrossfade=d={xfade}{out_a}"
        )
        last_v = out_v
        last_a = out_a
        offset += durations[i] - xfade

    filter_complex = ";".join(filter_parts)
    cmd = [
        resolve_executable("ffmpeg"), "-y",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", last_v,
        "-map", last_a,
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "18",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        str(out_path),
    ]
    run_command(cmd, timeout=CLIP_TIMEOUT_S, check=True, capture_output=True)
