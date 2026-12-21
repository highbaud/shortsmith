"""Face sampling, detection filtering and crop geometry for the reframe step.

Expected values are worked out by hand from the default config: the face
lands at 40% down a 1080x1920 output and fills 32% of its height, so the
target face height is 614.4 output px and the target face center is y=768.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import cv2
import pytest

from shortsmith.config import Config
from shortsmith.reframe._faces import (
    best_detection,
    capture_size,
    center_crop_geom,
    create_detector,
    crop_geom,
    filter_detections,
    median_face,
    sample_faces,
)

CFG = Config()


def _faces(n: int, h: float, cx: float = 960.0, cy: float = 540.0) -> list:
    return [(cx, cy, h, 0.9)] * n


# ---------------------------------------------------------------------------
# crop_geom
# ---------------------------------------------------------------------------


# A 256 px face on 1080p gives zoom 614.4/256 = 2.4: a 450x800 source window
# whose face sits 225 px from its left edge and 320 px from its top.
@pytest.mark.parametrize(
    ("face_x", "face_y", "expected"),
    [
        (960.0, 540.0, (450, 800, 735, 220)),  # centered
        (50.0, 540.0, (450, 800, 0, 220)),  # left edge: clamps to x=0
        (1900.0, 540.0, (450, 800, 1470, 220)),  # right edge: clamps to 1920-450
        (960.0, 10.0, (450, 800, 735, 0)),  # top edge: clamps to y=0
        (960.0, 1070.0, (450, 800, 735, 280)),  # bottom edge: clamps to 1080-800
    ],
)
def test_crop_geom_1080p_keeps_the_window_inside_the_frame(face_x, face_y, expected):
    assert crop_geom(face_x, face_y, 256.0, 1920, 1080, CFG) == expected


def test_crop_geom_1080p_200px_face():
    # zoom 3.072: window 351.56 x 625, face 175.78 px from its left edge.
    # The height comes out odd (625); the code does not round to even.
    assert crop_geom(960.0, 540.0, 200.0, 1920, 1080, CFG) == (352, 625, 784, 290)


def test_crop_geom_4k_centered():
    # 512 px face on 4K: zoom 1.2, window 900x1600.
    assert crop_geom(1920.0, 1080.0, 512.0, 3840, 2160, CFG) == (900, 1600, 1470, 440)


def test_crop_geom_4k_huge_face_stops_at_full_height_zoom():
    # A 1000 px face would want zoom 0.61; the floor is 1920/2160, which makes
    # the window 1215x2160 (full source height). Right edge clamps to 3840-1215.
    assert crop_geom(3800.0, 1080.0, 1000.0, 3840, 2160, CFG) == (1215, 2160, 2625, 0)


@pytest.mark.parametrize(
    ("w", "h", "expected"),
    [
        (1920, 1080, (608, 1080, 656, 0)),  # 607.5 rounds half-to-even -> 608
        (3840, 2160, (1215, 2160, 1312, 0)),  # 1312.5 rounds half-to-even -> 1312
        (500, 1080, (500, 1080, 0, 0)),  # narrower than 9:16: full width
    ],
)
def test_center_crop_geom(w, h, expected):
    assert center_crop_geom(w, h) == expected


# ---------------------------------------------------------------------------
# filter_detections
# ---------------------------------------------------------------------------


def test_filter_detections_empty():
    assert filter_detections([], 1920, 1080, CFG) == []


@pytest.mark.parametrize(
    ("src_h", "kept_h", "dropped_h"),
    [
        (1080, 180.0, 179.9),  # absolute floor (180) beats 8% of 1080
        (3000, 240.0, 239.9),  # relative floor (8% of 3000 = 240) beats 180
    ],
)
def test_filter_detections_height_floor(src_h, kept_h, dropped_h):
    raw = _faces(9, kept_h) + [(100.0, 100.0, dropped_h, 0.9)]
    assert filter_detections(raw, 1920, src_h, CFG) == _faces(9, kept_h)


def test_filter_detections_biggest_face_wins():
    # Floor is 70% of the 90th-percentile height (300) = 210.
    raw = _faces(10, 300.0) + [(960.0, 540.0, 211.0, 0.9), (960.0, 540.0, 209.0, 0.9)]
    used = filter_detections(raw, 1920, 1080, CFG)
    assert len(used) == 11
    assert (960.0, 540.0, 211.0, 0.9) in used
    assert (960.0, 540.0, 209.0, 0.9) not in used


def test_filter_detections_iqr_outliers():
    # Quartiles both sit at 960, so the IQR floors at 1 px and the window is
    # [957.5, 962.5], inclusive.
    raw = _faces(10, 300.0) + [
        (962.5, 540.0, 300.0, 0.9),
        (963.0, 540.0, 300.0, 0.9),
        (100.0, 540.0, 300.0, 0.9),
    ]
    used = filter_detections(raw, 1920, 1080, CFG)
    assert used == _faces(10, 300.0) + [(962.5, 540.0, 300.0, 0.9)]


def test_filter_detections_falls_back_to_height_set(caplog):
    # Biggest-face-wins keeps only the five 1000 px faces (< 8), so the
    # function falls back to all ten that clear the height floor.
    raw = _faces(5, 1000.0) + _faces(5, 200.0)
    with caplog.at_level(logging.WARNING):
        used = filter_detections(raw, 1920, 1080, CFG, label="clip.mp4")
    assert used == raw
    assert "clip.mp4: only 5 viable detections" in caplog.text


def test_filter_detections_small_height_set_is_used_as_is():
    raw = _faces(3, 300.0) + _faces(2, 100.0)
    assert filter_detections(raw, 1920, 1080, CFG) == _faces(3, 300.0)


def test_filter_detections_falls_back_to_raw_when_nothing_clears_the_floor(caplog):
    raw = _faces(4, 100.0)
    with caplog.at_level(logging.WARNING):
        assert filter_detections(raw, 1920, 1080, CFG) == raw
    assert caplog.text == ""  # no label, no warning


# ---------------------------------------------------------------------------
# median_face
# ---------------------------------------------------------------------------


def test_median_face_odd_and_even():
    odd = [(1.0, 10.0, 100.0, 0.9), (3.0, 30.0, 300.0, 0.9), (2.0, 20.0, 200.0, 0.9)]
    assert median_face(odd) == (2.0, 20.0, 200.0)
    even = [(1.0, 10.0, 100.0, 0.9), (3.0, 30.0, 300.0, 0.9)]
    assert median_face(even) == (2.0, 20.0, 200.0)


# ---------------------------------------------------------------------------
# sample_faces (hand-built capture and detector, no real video)
# ---------------------------------------------------------------------------


class _FakeCap:
    def __init__(self, n: int):
        self.frames = list(range(n))

    def read(self):
        return (True, self.frames.pop(0)) if self.frames else (False, None)


class _FakeDetector:
    """Frame i yields one face at x=i*10 with the score listed for it."""

    def __init__(self, scores: list[float]):
        self.scores = scores
        self.seen: list[int] = []

    def detect(self, frame):
        self.seen.append(frame)
        score = self.scores[frame]
        if score < 0:
            return None, None
        # A weaker second face, so the best-score pick is exercised.
        return None, [[frame * 10.0, 20.0, 40.0, 60.0, score], [0.0, 0.0, 10.0, 10.0, score / 2]]


def test_sample_faces_samples_every_nth_frame_and_drops_weak_scores():
    # Default: every 3rd frame, score threshold 0.7 (inclusive).
    scores = [0.9, 0, 0, 0.69, 0, 0, -1, 0, 0, 0.7]
    det = _FakeDetector(scores)
    raw = sample_faces(_FakeCap(len(scores)), det, CFG)
    assert det.seen == [0, 3, 6, 9]
    # Center = (x + w/2, y + h/2), height = h.
    assert raw == [(20.0, 50.0, 60.0, 0.9), (110.0, 50.0, 60.0, 0.7)]


def test_sample_faces_stops_at_end_frame():
    det = _FakeDetector([0.9] * 10)
    sample_faces(_FakeCap(10), det, CFG, end_frame=4)
    assert det.seen == [0, 3]


# ---------------------------------------------------------------------------
# best_detection, capture_size, create_detector
# ---------------------------------------------------------------------------


def test_best_detection_picks_the_top_score_as_center_and_height():
    faces = [[0.0, 0.0, 10.0, 10.0, 0.8], [100.0, 40.0, 60.0, 80.0, 0.95]]
    assert best_detection(faces, CFG) == (130.0, 80.0, 80.0, pytest.approx(0.95))


@pytest.mark.parametrize(
    ("faces", "expected"),
    [
        (None, None),
        ([], None),
        ([[0.0, 0.0, 10.0, 10.0, 0.69]], None),  # just under the 0.7 threshold
        ([[0.0, 0.0, 10.0, 10.0, 0.7]], (5.0, 5.0, 10.0, 0.7)),  # inclusive
    ],
)
def test_best_detection_edges(faces, expected):
    assert best_detection(faces, CFG) == expected


class _SizedCap:
    def __init__(self, w: int, h: int):
        self.size = {cv2.CAP_PROP_FRAME_WIDTH: w, cv2.CAP_PROP_FRAME_HEIGHT: h}
        self.released = False

    def get(self, prop):
        return self.size[prop]

    def release(self):
        self.released = True


def test_capture_size_returns_ints():
    assert capture_size(_SizedCap(1920.0, 1080.0), Path("a.mp4")) == (1920, 1080)


@pytest.mark.parametrize(("w", "h"), [(0, 1080), (1920, 0)])
def test_capture_size_releases_and_raises_on_a_zero_side(w, h):
    cap = _SizedCap(w, h)
    with pytest.raises(RuntimeError, match=r"Invalid video dimensions for a\.mp4"):
        capture_size(cap, Path("a.mp4"))
    assert cap.released


def test_create_detector_passes_model_size_and_thresholds(monkeypatch):
    calls = []
    monkeypatch.setattr(
        cv2,
        "FaceDetectorYN",
        SimpleNamespace(create=lambda *a: calls.append(a) or "detector"),
    )
    assert create_detector(CFG, 640, 360) == "detector"
    assert calls == [(str(CFG.yunet_model_path), "", (640, 360), 0.7, 0.3, 5000)]
