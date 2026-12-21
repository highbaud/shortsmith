"""Static reframe: one crop window for the whole clip.

The capture, the detector and the ffmpeg runner are fakes. Expected numbers
are worked out by hand: a 256 px face centered in a 1920x1080 source gives
zoom 614.4/256 = 2.4, a 450x800 window, and the face 225 px from its left
edge and 320 px from its top, so the window starts at (735, 220).
"""

from __future__ import annotations

from types import SimpleNamespace

import cv2
import pytest

from shortsmith.config import Config
from shortsmith.reframe import static


class _Cap:
    def __init__(self, w: int, h: int, n_frames: int = 10):
        self.size = {cv2.CAP_PROP_FRAME_WIDTH: w, cv2.CAP_PROP_FRAME_HEIGHT: h}
        self.frames = list(range(n_frames))
        self.released = False

    def get(self, prop):
        return self.size.get(prop, 0)

    def read(self):
        return (True, self.frames.pop(0)) if self.frames else (False, None)

    def release(self):
        self.released = True


class _Detector:
    def __init__(self, faces):
        self.faces = faces

    def detect(self, frame):
        return None, self.faces


# x, y, w, h, score: center (960, 540), height 256.
CENTERED_FACE = [[860.0, 412.0, 200.0, 256.0, 0.9]]


@pytest.fixture
def env(monkeypatch, tmp_path):
    model = tmp_path / "yunet.onnx"
    model.write_bytes(b"")
    cfg = Config(yunet_model_path=model)
    state = SimpleNamespace(cap=_Cap(1920, 1080), faces=CENTERED_FACE, created=[], vf=[], center=[])

    def create(*args):
        state.created.append(args)
        return _Detector(state.faces)

    monkeypatch.setattr(cv2, "FaceDetectorYN", SimpleNamespace(create=create))
    monkeypatch.setattr(static, "open_capture", lambda src: state.cap)
    monkeypatch.setattr(static, "run_ffmpeg_vf", lambda *a: state.vf.append(a))
    monkeypatch.setattr(static, "ffmpeg_center_crop", lambda *a: state.center.append(a))
    state.cfg = cfg
    return state


def test_reframe_one_crops_on_the_face(env, tmp_path):
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    static.reframe_one(src, out, env.cfg)

    assert env.vf == [(src, out, "crop=450:800:735:220,scale=1080:1920:flags=lanczos")]
    assert env.center == []
    assert env.cap.released
    assert env.created == [(str(env.cfg.yunet_model_path), "", (1920, 1080), 0.7, 0.3, 5000)]


def test_reframe_one_without_faces_uses_the_center_crop(env, tmp_path, caplog):
    env.faces = None
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    with caplog.at_level("WARNING"):
        static.reframe_one(src, out, env.cfg)

    assert env.center == [(src, out)]
    assert env.vf == []
    assert env.cap.released
    assert "No faces detected in in.mp4; using center crop" in caplog.text


def test_reframe_one_rejects_a_zero_sized_capture(env, tmp_path):
    env.cap = _Cap(0, 0)
    with pytest.raises(RuntimeError, match="Invalid video dimensions"):
        static.reframe_one(tmp_path / "in.mp4", tmp_path / "out.mp4", env.cfg)
    assert env.cap.released
    assert env.created == []


def test_reframe_one_releases_capture_when_detector_fails(env, monkeypatch, tmp_path):
    def failing_detector(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(static, "create_detector", failing_detector)
    with pytest.raises(RuntimeError, match="boom"):
        static.reframe_one(tmp_path / "in.mp4", tmp_path / "out.mp4", env.cfg)
    assert env.cap.released


def test_reframe_one_requires_the_yunet_model(tmp_path):
    cfg = Config(yunet_model_path=tmp_path / "missing.onnx")
    with pytest.raises(FileNotFoundError, match="YuNet model not found"):
        static.reframe_one(tmp_path / "in.mp4", tmp_path / "out.mp4", cfg)


def test_reframe_one_raises_when_the_capture_cannot_open(env, monkeypatch, tmp_path):
    # Real open_capture, fake OpenCV capture that refuses to open.
    from shortsmith.reframe import _faces

    monkeypatch.setattr(static, "open_capture", _faces.open_capture)
    monkeypatch.setattr(cv2, "VideoCapture", lambda path: SimpleNamespace(isOpened=lambda: False))
    src = tmp_path / "in.mp4"
    src.write_bytes(b"")
    with pytest.raises(RuntimeError, match="Cannot open"):
        static.reframe_one(src, tmp_path / "out.mp4", env.cfg)
    assert env.vf == [] and env.center == []


def test_reframe_one_raises_when_the_source_is_missing(env, monkeypatch, tmp_path):
    from shortsmith.reframe import _faces

    monkeypatch.setattr(static, "open_capture", _faces.open_capture)
    with pytest.raises(FileNotFoundError):
        static.reframe_one(tmp_path / "nope.mp4", tmp_path / "out.mp4", env.cfg)
