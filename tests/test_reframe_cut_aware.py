"""reframe_one_cut_aware: static fallback for one shot, filter-complex for several.

Everything that touches video is a fake. Cut detection, probing, capture and
the two ffmpeg runners are patched on the module that looks them up.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shortsmith.config import Config
from shortsmith.reframe import cut_aware


class _Cap:
    def __init__(self) -> None:
        self.released = False

    def get(self, prop):
        return 25.0

    def release(self):
        self.released = True


@pytest.fixture
def env(monkeypatch, tmp_path):
    model = tmp_path / "yunet.onnx"
    model.write_bytes(b"")
    state = SimpleNamespace(
        cfg=Config(yunet_model_path=model),
        cap=_Cap(),
        cuts=[],
        static=[],
        complex=[],
    )
    monkeypatch.setattr(cut_aware, "open_capture", lambda src: state.cap)
    monkeypatch.setattr(cut_aware, "capture_size", lambda cap, src: (1920, 1080))
    monkeypatch.setattr(cut_aware, "probe_duration", lambda src: 10.0)
    monkeypatch.setattr(cut_aware, "_detect_cuts", lambda src, cfg: state.cuts)
    monkeypatch.setattr(cut_aware, "reframe_one", lambda *a: state.static.append(a))
    monkeypatch.setattr(cut_aware, "create_detector", lambda *a: "detector")
    monkeypatch.setattr(
        cut_aware,
        "_per_shot_crops",
        lambda cap, det, shots, fps, w, h, cfg: [(450, 800, 735, 220)] * len(shots),
    )
    monkeypatch.setattr(cut_aware, "run_ffmpeg_filter_complex", lambda *a: state.complex.append(a))
    return state


def test_no_cuts_falls_back_to_the_static_reframe(env, tmp_path):
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    cut_aware.reframe_one_cut_aware(src, out, env.cfg)

    assert env.static == [(src, out, env.cfg)]
    assert env.complex == []
    assert env.cap.released


def test_two_shots_run_one_filter_complex_and_skip_the_static_reframe(env, tmp_path):
    env.cuts = [4.0]
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    cut_aware.reframe_one_cut_aware(src, out, env.cfg)

    assert env.static == []
    assert len(env.complex) == 1
    run_src, run_out, graph = env.complex[0]
    assert (run_src, run_out) == (src, out)
    assert "trim=start=0.000:end=4.000" in graph
    assert "trim=start=4.000:end=10.000" in graph
    assert graph.endswith("[v0][v1]concat=n=2:v=1:a=0[outv]")
    assert env.cap.released


def test_capture_is_released_when_cut_detection_fails(env, monkeypatch, tmp_path):
    def failing_detection(src, cfg):
        raise RuntimeError("scene detection broke")

    monkeypatch.setattr(cut_aware, "_detect_cuts", failing_detection)

    with pytest.raises(RuntimeError, match="scene detection broke"):
        cut_aware.reframe_one_cut_aware(tmp_path / "in.mp4", tmp_path / "out.mp4", env.cfg)

    assert env.cap.released
    assert env.static == []
