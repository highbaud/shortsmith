"""Static crop: one window for the whole clip (single-speaker talking head)."""
from __future__ import annotations

import logging
from pathlib import Path

from ..config import Config
from ._faces import _crop_geom, _filter_detections, _median_face, _open_capture, _sample_faces
from ._ffmpeg import _ffmpeg_center_crop, _run_ffmpeg_vf

log = logging.getLogger(__name__)


def reframe_one(src_video: Path, out_video: Path, cfg: Config) -> None:
    """Single static crop for the whole clip (single-speaker talking head).

    Detect the speaker's face over the clip, compute one social-safe crop that
    places the face at the configured target position/height, then crop + scale
    via ffmpeg. Output is identical to the pre-refactor implementation.
    """
    if not cfg.yunet_model_path.exists():
        raise FileNotFoundError(f"YuNet model not found at {cfg.yunet_model_path}")

    import cv2  # lazy import

    cap = _open_capture(src_video)
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if src_w == 0 or src_h == 0:
        cap.release()
        raise RuntimeError(f"Invalid video dimensions for {src_video}")

    detector = cv2.FaceDetectorYN.create(
        str(cfg.yunet_model_path), "", (src_w, src_h),
        cfg.yunet_score_threshold, 0.3, 5000,
    )
    raw = _sample_faces(cap, detector, cfg)
    cap.release()

    if not raw:
        log.warning("No faces detected in %s; using center crop", src_video.name)
        _ffmpeg_center_crop(src_video, out_video)
        return

    used = _filter_detections(raw, src_w, src_h, cfg, label=src_video.name)
    avg_x, avg_y, avg_h = _median_face(used)
    cw, ch, cx, cy = _crop_geom(avg_x, avg_y, avg_h, src_w, src_h, cfg)

    log.info("Reframe %s: %d raw -> %d filt, src face=(%.0f,%.0f,h=%.0f) "
             "crop=(%d,%d,%dx%d)", src_video.name, len(raw), len(used),
             avg_x, avg_y, avg_h, cx, cy, cw, ch)

    vf = f"crop={cw}:{ch}:{cx}:{cy},scale=1080:1920:flags=lanczos"
    _run_ffmpeg_vf(src_video, out_video, vf)
