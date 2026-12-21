"""Pick the caption safe-band and size the caption type for a short."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from shortsmith.config import Config
from shortsmith.records import CaptionBand

if TYPE_CHECKING:
    import cv2

PLATFORM_BANDS: dict[str, CaptionBand] = {
    "tiktok": {"top": 0.60, "bottom": 0.78},
    "instagram": {"top": 0.58, "bottom": 0.76},
    "youtube": {"top": 0.62, "bottom": 0.82},
    "generic": {"top": 0.60, "bottom": 0.80},
}

_BAND_H = 0.13

_BAND_GAP = 0.025

_BOTTOM_UI_LIMIT = {"tiktok": 0.86, "instagram": 0.84, "youtube": 0.90, "generic": 0.88}

_TOP_LIMIT = 0.05


def _choose_band(face_top: float, face_bottom: float, platform: str) -> CaptionBand:
    """Pure band-selection given the face's vertical extent (fractions of frame
    height). Below the chin if the band fits above the bottom-UI limit, else
    above the head if it clears the top edge, else the static platform band.

    Split out from _face_aware_band so the geometry is unit-testable without a
    video / OpenCV.
    """
    default = PLATFORM_BANDS.get(platform, PLATFORM_BANDS["generic"])
    bottom_limit = _BOTTOM_UI_LIMIT.get(platform, _BOTTOM_UI_LIMIT["generic"])

    below_top = face_bottom + _BAND_GAP
    if below_top + _BAND_H <= bottom_limit:
        return {"top": round(below_top, 4), "bottom": round(below_top + _BAND_H, 4)}

    above_bottom = face_top - _BAND_GAP
    above_top = above_bottom - _BAND_H
    if above_top >= _TOP_LIMIT:
        return {"top": round(above_top, 4), "bottom": round(above_bottom, 4)}

    return default  # face fills the frame — no clean spot, keep default


def _sample_face_extents(
    cv: ModuleType,
    cap: cv2.VideoCapture,
    detector: cv2.FaceDetectorYN,
    total: int,
    H: int,
    thr: float,
) -> tuple[list[float], list[float]]:
    """Face top and chin (fractions of frame height) from evenly spaced frames."""
    tops: list[float] = []
    bottoms: list[float] = []
    n = 12
    idxs = [int(total * i / (n + 1)) for i in range(1, n + 1)] if total > n else list(range(total))
    for fi in idxs:
        cap.set(cv.CAP_PROP_POS_FRAMES, fi)
        ret, frame = cap.read()
        if not ret:
            continue
        _, faces = detector.detect(frame)
        if faces is not None and len(faces) > 0:
            best = max(faces, key=lambda f: f[-1])
            if float(best[-1]) >= thr:
                y, h = float(best[1]), float(best[3])
                tops.append(max(0.0, y / H))
                bottoms.append(min(1.0, (y + h) / H))
    return tops, bottoms


def _face_aware_band(base_abs: Path, platform: str) -> CaptionBand:
    """Pick a caption safe-band that avoids the speaker's face.

    Samples frames from the base render, finds the face's vertical extent with
    YuNet (same model reframe uses), and places the band in the clear space:
    below the chin if it fits above the platform's bottom-UI zone, else above
    the head. Falls back to the static platform band if no face is found or
    OpenCV / the model is unavailable.
    """
    default = PLATFORM_BANDS.get(platform, PLATFORM_BANDS["generic"])
    try:
        import cv2
    except (ImportError, OSError):
        return default

    cfg = Config()
    model = cfg.yunet_model_path
    if not model or not Path(model).exists():
        return default

    cap = cv2.VideoCapture(str(base_abs))
    if not cap.isOpened():
        return default
    try:
        W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1080
        H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 1920
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        thr = float(cfg.yunet_score_threshold)
        try:
            detector = cv2.FaceDetectorYN.create(str(model), "", (W, H), thr, 0.3, 5000)
        except Exception:
            return default

        tops, bottoms = _sample_face_extents(cv2, cap, detector, total, H, thr)
    finally:
        cap.release()

    if len(bottoms) < 3:
        return default

    def pct(arr: list[float], p: float) -> float:
        arr = sorted(arr)
        k = min(len(arr) - 1, max(0, round(p * (len(arr) - 1))))
        return arr[k]

    # 80th pct chin (respects downward head moves without chasing one outlier);
    # 20th pct hairline for the above-head option.
    return _choose_band(pct(tops, 0.20), pct(bottoms, 0.80), platform)


CAPTION_MAX_WORDS = 3

CAPTION_FONT_PX = 96


def fit_caption_font(
    band: CaptionBand,
    max_words: int = CAPTION_MAX_WORDS,
    height: int = 1920,
    default: int = CAPTION_FONT_PX,
) -> int:
    """Largest caption type size that still fits `max_words` stacked lines
    inside `band`, never larger than the default.

    Normal shorts have a face on one side of the band and open frame on the
    other, so an overflowing caption is untidy at worst. A split-stack band has
    a face on BOTH sides, so it has to fit. Worst case is every word on its own
    line, which is what this sizes for.
    """
    band_px = (float(band["bottom"]) - float(band["top"])) * height
    usable = band_px - 32  # the 8px top/bottom margin on each word span
    if max_words <= 0 or usable <= 0:
        return default
    return int(max(48, min(default, usable / (max_words * 1.05))))


def auto_band(base_abs: Path, platform: str, captions: bool) -> CaptionBand:
    if captions:
        return _face_aware_band(base_abs, platform)
    return PLATFORM_BANDS.get(platform, PLATFORM_BANDS["generic"])
