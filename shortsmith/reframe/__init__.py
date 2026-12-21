"""Step 7: Reframe 1920x1080 landscape -> 1080x1920 vertical (9:16) using
YuNet face detection.

Two modes:

1. Static crop (default, single-speaker). One crop position for the whole clip,
   chosen from a robust statistic of the speaker's face over the clip. Perfect
   for talking-head footage where the speaker barely moves.

2. Cut-aware crop (``cfg.reframe_cut_aware`` or per-clip ``manifest["multicam"]``).
   For MULTICAM / two-speaker footage that the editor already cut into
   single-speaker shots (e.g. a podcast that hard-cuts between the host's camera
   and the guest's camera). A single static crop would average the two speakers'
   on-screen positions and frame both badly. Instead we:
     - detect the camera cuts (ffmpeg scene detection),
     - compute an INDEPENDENT face crop for each shot using the same robust
       logic as the static path,
     - stitch the shots back with one ffmpeg ``filter_complex`` that segments the
       VIDEO per shot but leaves the AUDIO as a single untouched stream, so A/V
       stays perfectly in sync (no concat-demuxer priming gaps).
   No speaker diarization is needed — the edit already did the speaker-switching;
   we just follow whoever is on screen in each shot.

Robustness rules for the static crop (v2), reused per-shot by the cut-aware path:
- Sample frequently (every N frames, default 3).
- Reject detections with confidence below threshold.
- Reject detections whose bbox height is implausible (too small = probably a
  logo / chat avatar / overlay face).
- Biggest-face-wins: the speaker is the largest face in a talking-head frame.
- Reject detections far outside the IQR of the shot's detections (outlier
  defense — single misfire on a graphic must not pull the crop).
- After filtering, if too few detections remain, fall back to a looser set, then
  to a center crop.
- Use a robust statistic (median) of the filtered detections.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from ..config import Config
from ..records import ClipManifest, current_media
from ._ffmpeg import ffmpeg_center_crop
from .cut_aware import reframe_one_cut_aware
from .split_stack import reframe_one_split_stack
from .static import reframe_one

log = logging.getLogger(__name__)


def reframe_all(
    clip_manifests: list[ClipManifest],
    work_dir: Path,
    cfg: Config,
) -> list[ClipManifest]:
    vertical_dir = work_dir / "vertical"
    vertical_dir.mkdir(parents=True, exist_ok=True)

    global_cut_aware = bool(cfg.reframe_cut_aware)
    global_layout = str(cfg.reframe_layout).lower()

    for m in clip_manifests:
        rank = m["rank"]
        src = current_media(m)
        out = vertical_dir / f"short-{rank:02d}.mp4"
        # Per-clip overrides win (one run can mix single-speaker, multicam and
        # gallery clips); else fall back to the run-level config.
        layout = str(m.get("layout", global_layout)).lower()
        cut_aware = bool(m.get("multicam", global_cut_aware))
        try:
            if layout in ("split-stack", "auto"):
                band = reframe_one_split_stack(
                    src,
                    out,
                    cfg,
                    required=(layout == "split-stack"),
                    preset=m.get("layout_preset"),
                )
                if band is not None:
                    # Tell the caption layer to sit in the gap between the two
                    # speaker squares instead of auto-placing around a face.
                    m["caption_band"] = band
                    m["layout"] = "split-stack"
                elif cut_aware:
                    reframe_one_cut_aware(src, out, cfg)
                else:
                    reframe_one(src, out, cfg)
            elif cut_aware:
                reframe_one_cut_aware(src, out, cfg)
            else:
                reframe_one(src, out, cfg)
            m["vertical_path"] = str(out)
        except Exception as e:
            log.warning(
                "Reframe failed for clip %d (%s); using center crop", rank, _ffmpeg_reason(e)
            )
            try:
                ffmpeg_center_crop(src, out)
            except Exception as e2:  # noqa: BLE001
                # The center crop is the last resort, so a failure here is this
                # clip's failure, not the batch's: leave vertical_path unset and
                # let step 8 ship the 16:9 cut rather than abandoning every
                # clip that comes after this one.
                log.error(
                    "Center-crop fallback also failed for clip %d (%s); "
                    "shipping the un-reframed clip",
                    rank,
                    _ffmpeg_reason(e2),
                )
                continue
            m["vertical_path"] = str(out)

    return clip_manifests


def _ffmpeg_reason(e: Exception) -> str:
    """A failed ffmpeg call carries its diagnosis in captured stderr, which
    `str(CalledProcessError)` drops. Without it every reframe failure logs the
    same unusable "returned non-zero exit status" line."""
    if isinstance(e, subprocess.CalledProcessError) and e.stderr:
        err = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else e.stderr
        return f"{e}: {err.strip()[-400:]}"
    return str(e)
