"""Face sampling, detection filtering and crop geometry shared by the
reframe modes."""

from __future__ import annotations

import logging
import statistics
from pathlib import Path
from typing import TYPE_CHECKING

from ..config import Config

if TYPE_CHECKING:
    import cv2
    from cv2.typing import MatLike

log = logging.getLogger(__name__)

# Each detection row: (cx, cy, h, score).
Detection = tuple[float, float, float, float]


def open_capture(src_video: Path) -> cv2.VideoCapture:
    import cv2  # lazy import

    if not src_video.exists():
        raise FileNotFoundError(src_video)
    cap = cv2.VideoCapture(str(src_video))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open {src_video}")
    return cap


def capture_size(cap: cv2.VideoCapture, src_video: Path) -> tuple[int, int]:
    """(width, height) of an open capture; releases it and raises if either is 0."""
    import cv2  # lazy import

    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if src_w == 0 or src_h == 0:
        cap.release()
        raise RuntimeError(f"Invalid video dimensions for {src_video}")
    return src_w, src_h


def create_detector(cfg: Config, width: int, height: int) -> cv2.FaceDetectorYN:
    """YuNet face detector sized for a `width` x `height` input."""
    import cv2  # lazy import

    return cv2.FaceDetectorYN.create(
        str(cfg.yunet_model_path),
        "",
        (width, height),
        cfg.yunet_score_threshold,
        0.3,
        5000,
    )


def best_detection(faces: MatLike | None, cfg: Config) -> Detection | None:
    """The highest-scoring face of one detector result as (cx, cy, h, score),
    or None when there is none or it scores under the YuNet threshold."""
    if faces is None or len(faces) == 0:
        return None
    best = max(faces, key=lambda f: f[-1])
    score = float(best[-1])
    if score < cfg.yunet_score_threshold:
        return None
    x, y, w, h = float(best[0]), float(best[1]), float(best[2]), float(best[3])
    return (x + w / 2.0, y + h / 2.0, h, score)


def sample_faces(
    cap: cv2.VideoCapture,
    detector: cv2.FaceDetectorYN,
    cfg: Config,
    start_frame: int = 0,
    end_frame: int | None = None,
) -> list[Detection]:
    """Run YuNet over [start_frame, end_frame) and return the most-confident
    face per sampled frame as (cx, cy, h, score)."""
    import cv2  # lazy import

    sample = max(1, cfg.reframe_sample_every)
    raw: list[Detection] = []
    if start_frame > 0:
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    frame_idx = start_frame
    while True:
        if end_frame is not None and frame_idx >= end_frame:
            break
        ret, frame = cap.read()
        if not ret:
            break
        if (frame_idx - start_frame) % sample == 0:
            _, faces = detector.detect(frame)
            det = best_detection(faces, cfg)
            if det is not None:
                raw.append(det)
        frame_idx += 1
    return raw


def filter_detections(
    raw: list[Detection], src_w: int, src_h: int, cfg: Config, label: str = ""
) -> list[Detection]:
    """Robust filtering: absolute-height floor -> biggest-face-wins ->
    IQR outlier rejection -> small-set fallback. Returns the set to take the
    median of (never empty if raw was non-empty)."""
    if not raw:
        return []

    # 1a. Absolute minimum face height (resolution-aware).
    abs_min_h_frac = cfg.reframe_min_face_h_frac
    abs_min_h = max(cfg.reframe_min_face_h, src_h * abs_min_h_frac)
    filt0 = [d for d in raw if d[2] >= abs_min_h]

    # 1b. Biggest-face-wins: reject faces smaller than 70% of the 90th-percentile
    #     face height (rules out PIP avatars / chat thumbnails / graphic faces).
    if filt0:
        hs_sorted = sorted(d[2] for d in filt0)
        h90 = hs_sorted[max(0, int(len(hs_sorted) * 0.90) - 1)]
        big_floor = h90 * 0.70
        filt1 = [d for d in filt0 if d[2] >= big_floor]
    else:
        filt1 = []

    # 2. IQR outlier rejection on x/y centers (needs >= 6 samples).
    if len(filt1) >= 6:
        xs = sorted(d[0] for d in filt1)
        ys = sorted(d[1] for d in filt1)
        n = len(filt1)
        q1_x, q3_x = xs[n // 4], xs[(3 * n) // 4]
        q1_y, q3_y = ys[n // 4], ys[(3 * n) // 4]
        iqr_x = max(q3_x - q1_x, 1.0)
        iqr_y = max(q3_y - q1_y, 1.0)
        lo_x, hi_x = q1_x - 2.5 * iqr_x, q3_x + 2.5 * iqr_x
        lo_y, hi_y = q1_y - 2.5 * iqr_y, q3_y + 2.5 * iqr_y
        filt2 = [d for d in filt1 if lo_x <= d[0] <= hi_x and lo_y <= d[1] <= hi_y]
    else:
        filt2 = filt1

    # 3. Fallback if too few survive — prefer the abs-height set over raw.
    used = filt2
    if len(used) < 8:
        if label:
            log.warning(
                "%s: only %d viable detections after filtering; falling back to looser set.",
                label,
                len(used),
            )
        used = filt0 if len(filt0) >= 8 else (filt0 or raw)
    return used


def median_face(used: list[Detection]) -> tuple[float, float, float]:
    """Median (center-x, center-y, height) of a filtered detection set.

    The median is what keeps a stray misfire from dragging the crop; taking it
    per-axis over the same set is the one statistic all three reframe modes
    agree on.
    """
    return (
        statistics.median(d[0] for d in used),
        statistics.median(d[1] for d in used),
        statistics.median(d[2] for d in used),
    )


def crop_geom(
    avg_face_x: float, avg_face_y: float, avg_face_h: float, src_w: int, src_h: int, cfg: Config
) -> tuple[int, int, int, int]:
    """Compute (crop_w, crop_h, crop_x, crop_y) ints placing the face at the
    configured target position/height in the 1080x1920 output, clamped to the
    source. Mirrors the original static-crop math exactly."""
    # Sanity clamp: keep the median off the extreme edges (else the crop is
    # mostly empty background).
    edge_margin_x = src_w * 0.10
    edge_margin_y = src_h * 0.10
    avg_face_x = max(edge_margin_x, min(avg_face_x, src_w - edge_margin_x))
    avg_face_y = max(edge_margin_y, min(avg_face_y, src_h - edge_margin_y))

    output_target_y = 1920 * cfg.face_target_y
    output_target_h = 1920 * cfg.face_target_height

    zoom = output_target_h / max(avg_face_h, 1.0)
    min_zoom = max(1080.0 / src_w, 1920.0 / src_h)
    if zoom < min_zoom:
        zoom = min_zoom

    crop_w_src = 1080.0 / zoom
    crop_h_src = 1920.0 / zoom
    crop_x = avg_face_x - 540.0 / zoom
    crop_y = avg_face_y - output_target_y / zoom
    crop_x = max(0.0, min(crop_x, src_w - crop_w_src))
    crop_y = max(0.0, min(crop_y, src_h - crop_h_src))

    return (int(round(crop_w_src)), int(round(crop_h_src)), int(round(crop_x)), int(round(crop_y)))


def center_crop_geom(src_w: int, src_h: int) -> tuple[int, int, int, int]:
    """Numeric 9:16 center-crop tuple (fallback when no face is found)."""
    cw = int(round(src_h * 9.0 / 16.0))
    cw = min(cw, src_w)
    ch = src_h
    cx = int(round((src_w - cw) / 2.0))
    return (cw, ch, cx, 0)
