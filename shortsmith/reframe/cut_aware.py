"""Cut-aware crop for multicam / two-speaker footage: one window per shot."""
from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

from .._media import probe_duration
from .._process import resolve_executable
from ..config import Config
from ._faces import (
    _center_crop_geom,
    _crop_geom,
    _filter_detections,
    _median_face,
    _open_capture,
    _sample_faces,
)
from ._ffmpeg import _run_ffmpeg_filter_complex
from .static import reframe_one

log = logging.getLogger(__name__)

_SHOWINFO_PTS = re.compile(r"pts_time:(\d+(?:\.\d+)?)")


def _detect_cuts(src_video: Path, cfg: Config) -> list[float]:
    """Return sorted camera-cut timestamps (seconds) via ffmpeg scene detection.

    A multicam podcast hard-cuts between two very different camera feeds, so the
    scene score spikes at each cut. Threshold defaults to 0.30 — high enough to
    ignore in-shot motion, low enough to catch a cut to a different room.
    """
    thr = float(cfg.reframe_scene_threshold)
    proc = subprocess.run(
        [resolve_executable("ffmpeg"), "-i", str(src_video),
         "-filter:v", f"select='gt(scene,{thr})',showinfo",
         "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode:
        # No cuts means one shot, so say why this clip gets a single crop.
        log.warning("Scene detection failed for %s (exit %d); framing it as one shot",
                    src_video.name, proc.returncode)
    # showinfo writes to stderr.
    cuts = sorted({float(m) for m in _SHOWINFO_PTS.findall(proc.stderr)})
    return [t for t in cuts if t > 0.0]


def _shot_boundaries(cuts: list[float], duration: float,
                     min_shot: float) -> list[tuple[float, float]]:
    """Turn cut timestamps into [start, end) shot spans, merging shots shorter
    than ``min_shot`` into their predecessor so tiny flickers don't fragment the
    filtergraph."""
    bounds = [0.0] + [c for c in cuts if 0.0 < c < duration] + [duration]
    bounds = sorted(set(bounds))
    shots: list[tuple[float, float]] = []
    for i in range(len(bounds) - 1):
        a, b = bounds[i], bounds[i + 1]
        if b - a < min_shot and shots:
            shots[-1] = (shots[-1][0], b)  # merge into previous
        else:
            shots.append((a, b))
    # If the very first shot ended up too short and there was nothing to merge
    # into, fold it forward into the next one.
    if len(shots) >= 2 and shots[0][1] - shots[0][0] < min_shot:
        shots[1] = (shots[0][0], shots[1][1])
        shots = shots[1:]
    return shots


def _per_shot_crops(cap, detector, shots: list[tuple[float, float]], fps: float,
                    src_w: int, src_h: int,
                    cfg: Config) -> list[tuple[int, int, int, int]]:
    """One crop window per shot, framed on whoever that shot is pointed at.

    A shot the detector finds nobody in gets the center crop rather than the
    previous shot's window, so a cutaway to a slide never inherits a face
    position that is not there any more.
    """
    crops: list[tuple[int, int, int, int]] = []
    for (a, b) in shots:
        raw = _sample_faces(cap, detector, cfg,
                            start_frame=int(round(a * fps)),
                            end_frame=int(round(b * fps)))
        if raw:
            used = _filter_detections(raw, src_w, src_h, cfg)
            avg_x, avg_y, avg_h = _median_face(used)
            crops.append(_crop_geom(avg_x, avg_y, avg_h, src_w, src_h, cfg))
        else:
            crops.append(_center_crop_geom(src_w, src_h))
    return crops


def _cut_aware_filtergraph(shots: list[tuple[float, float]],
                           crops: list[tuple[int, int, int, int]]) -> str:
    """Trim each shot, crop it to its own window, scale, then concat the lot.

    Video only (`a=0`): the audio is mapped straight from the source as one
    continuous stream, so A/V cannot drift the way a concat demuxer's priming
    gaps make it drift.
    """
    parts: list[str] = []
    labels: list[str] = []
    for i, ((a, b), (cw, ch, cx, cy)) in enumerate(zip(shots, crops, strict=True)):
        lbl = f"v{i}"
        parts.append(
            f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS,"
            f"crop={cw}:{ch}:{cx}:{cy},scale=1080:1920:flags=lanczos,"
            f"setsar=1[{lbl}]"
        )
        labels.append(f"[{lbl}]")
    concat = f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0[outv]"
    return ";".join(parts + [concat])


def reframe_one_cut_aware(src_video: Path, out_video: Path, cfg: Config) -> None:
    """Cut-aware reframe for multicam/two-speaker footage.

    Detect camera cuts, compute an independent face crop per shot, and stitch
    the per-shot crops with a single ffmpeg filter_complex. The audio is mapped
    straight from the source as one continuous stream, so A/V never drifts.
    """
    if not cfg.yunet_model_path.exists():
        raise FileNotFoundError(f"YuNet model not found at {cfg.yunet_model_path}")

    import cv2  # lazy import

    cap = _open_capture(src_video)
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    if src_w == 0 or src_h == 0:
        cap.release()
        raise RuntimeError(f"Invalid video dimensions for {src_video}")

    duration = probe_duration(src_video)
    min_shot = float(cfg.reframe_min_shot_seconds)
    cuts = _detect_cuts(src_video, cfg)
    shots = _shot_boundaries(cuts, duration, min_shot)

    # No real cuts -> nothing multicam to handle; use the cheaper static path so
    # the output matches the single-speaker pipeline exactly.
    if len(shots) <= 1:
        cap.release()
        log.info("Cut-aware %s: no camera cuts found; using static crop",
                 src_video.name)
        reframe_one(src_video, out_video, cfg)
        return

    detector = cv2.FaceDetectorYN.create(
        str(cfg.yunet_model_path), "", (src_w, src_h),
        cfg.yunet_score_threshold, 0.3, 5000,
    )
    crops = _per_shot_crops(cap, detector, shots, fps, src_w, src_h, cfg)
    cap.release()

    log.info("Cut-aware %s: %d cuts -> %d shots, per-shot crops computed",
             src_video.name, len(cuts), len(shots))

    _run_ffmpeg_filter_complex(src_video, out_video,
                               _cut_aware_filtergraph(shots, crops))
