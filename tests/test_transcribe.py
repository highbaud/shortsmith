"""Whisper transcription: model options, word output and error hints."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from shortsmith import transcribe as tr
from shortsmith import word_pauses
from shortsmith.config import Config


class FakeModel:
    # The fake_whisper fixture sets these before each test; no shared mutable defaults.
    created: list[tuple]
    transcribe_calls: list[tuple]
    segments: list
    error: Exception | None

    def __init__(self, name, device, compute_type):
        if FakeModel.error:
            raise FakeModel.error
        FakeModel.created.append((name, device, compute_type))

    def transcribe(self, path, **kwargs):
        FakeModel.transcribe_calls.append((path, kwargs))
        return iter(FakeModel.segments), SimpleNamespace()


def _w(text, start, end):
    return SimpleNamespace(word=text, start=start, end=end)


@pytest.fixture
def fake_whisper(monkeypatch):
    FakeModel.created, FakeModel.transcribe_calls = [], []
    FakeModel.segments, FakeModel.error = [], None
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeModel))
    # ffmpeg is the system boundary for pause measurement; report "unmeasurable".
    monkeypatch.setattr(word_pauses, "measure_levels", lambda path: None)
    return FakeModel


@pytest.fixture
def cfg():
    return Config(
        whisper_model="small",
        whisper_device="cpu",
        whisper_compute_type="int8",
        whisper_initial_prompt="Glossary here",
    )


def test_segments_to_words_strips_text_rounds_times_and_flattens():
    segments = [
        SimpleNamespace(words=[_w(" Hello", 0.12345, 0.5), _w(" world.", 0.5, 1.23456)]),
        SimpleNamespace(words=None),
        SimpleNamespace(words=[_w(" Again", 2.0, 2.0004)]),
    ]
    assert tr.segments_to_words(segments) == [
        {"text": "Hello", "start": 0.123, "end": 0.5},
        {"text": "world.", "start": 0.5, "end": 1.235},
        {"text": "Again", "start": 2.0, "end": 2.0},
    ]


def test_transcribe_writes_and_returns_words(fake_whisper, cfg, tmp_path):
    fake_whisper.segments = [SimpleNamespace(words=[_w(" Hi", 0.0, 0.4), _w(" there", 0.4, 0.9)])]
    video, out = tmp_path / "talk.mp4", tmp_path / "deep" / "out" / "words.json"

    words = tr.transcribe(video, out, cfg)

    expected = [
        {"text": "Hi", "start": 0.0, "end": 0.4},
        {"text": "there", "start": 0.4, "end": 0.9},
    ]
    assert words == expected
    assert json.loads(out.read_text(encoding="utf-8")) == expected


def test_transcribe_passes_config_options_to_the_model(fake_whisper, cfg, tmp_path):
    video = tmp_path / "talk.mp4"
    tr.transcribe(video, tmp_path / "w.json", cfg)

    assert fake_whisper.created == [("small", "cpu", "int8")]
    path, kwargs = fake_whisper.transcribe_calls[0]
    assert path == str(video)
    assert kwargs == {
        "word_timestamps": True,
        "initial_prompt": "Glossary here",
        "vad_filter": True,
        "vad_parameters": {"min_silence_duration_ms": 250},
    }


def test_empty_initial_prompt_is_sent_as_none(fake_whisper, tmp_path):
    cfg = Config(whisper_initial_prompt="")
    tr.transcribe(tmp_path / "talk.mp4", tmp_path / "w.json", cfg)
    assert fake_whisper.transcribe_calls[0][1]["initial_prompt"] is None


def test_known_mishearing_is_respelled_in_output(fake_whisper, cfg, tmp_path):
    fake_whisper.segments = [SimpleNamespace(words=[_w(" Ginsler's", 0.0, 0.5)])]
    words = tr.transcribe(tmp_path / "talk.mp4", tmp_path / "w.json", cfg)
    assert words[0]["text"] == "Gensler's"


def test_reuses_sibling_transcript_without_loading_the_model(fake_whisper, cfg, tmp_path):
    (tmp_path / "transcript-xrp.json").write_text(
        json.dumps([{"text": "cached", "start": 0.0, "end": 1.0}]), encoding="utf-8"
    )
    out = tmp_path / "w.json"

    words = tr.transcribe(tmp_path / "xrp-talk.mp4", out, cfg)

    assert words == [{"text": "cached", "start": 0.0, "end": 1.0}]
    assert json.loads(out.read_text(encoding="utf-8")) == words
    assert fake_whisper.created == []


def test_reuse_picks_the_longest_matching_tag(fake_whisper, cfg, tmp_path):
    for tag, text in (("xrp", "short"), ("xrp-deaton", "long")):
        (tmp_path / f"transcript-{tag}.json").write_text(
            json.dumps([{"text": text, "start": 0.0, "end": 1.0}]), encoding="utf-8"
        )

    words = tr.transcribe(tmp_path / "xrp-deaton.mp4", tmp_path / "w.json", cfg)

    assert words[0]["text"] == "long"


@pytest.mark.parametrize("saved", [
    [{"text": "cached", "start": 0.0}],
    {"text": "cached", "start": 0.0, "end": 1.0},
])
def test_reused_sibling_transcript_must_hold_timed_words(fake_whisper, cfg, tmp_path, saved):
    (tmp_path / "transcript-xrp.json").write_text(json.dumps(saved), encoding="utf-8")
    out = tmp_path / "w.json"

    with pytest.raises(ValueError, match=r"Invalid words in .*transcript-xrp\.json"):
        tr.transcribe(tmp_path / "xrp-talk.mp4", out, cfg)

    assert not out.exists()
    assert fake_whisper.created == []


def test_non_matching_sibling_transcript_is_ignored(fake_whisper, cfg, tmp_path):
    (tmp_path / "transcript-other.json").write_text("[]", encoding="utf-8")
    fake_whisper.segments = [SimpleNamespace(words=[_w("fresh", 0.0, 1.0)])]

    words = tr.transcribe(tmp_path / "talk.mp4", tmp_path / "w.json", cfg)

    assert [w["text"] for w in words] == ["fresh"]
    assert len(fake_whisper.created) == 1


def test_reuse_existing_false_runs_whisper_even_with_a_matching_sibling(
    fake_whisper, cfg, tmp_path
):
    (tmp_path / "transcript-talk.json").write_text("[]", encoding="utf-8")
    fake_whisper.segments = [SimpleNamespace(words=[_w("fresh", 0.0, 1.0)])]

    words = tr.transcribe(tmp_path / "talk.mp4", tmp_path / "w.json", cfg, reuse_existing=False)

    assert [w["text"] for w in words] == ["fresh"]


def test_model_failure_becomes_runtime_error_with_hint(fake_whisper, cfg, tmp_path):
    fake_whisper.error = MemoryError("CUDA out of memory")
    out = tmp_path / "w.json"

    with pytest.raises(RuntimeError, match="ran out of GPU memory on model 'small'") as exc:
        tr.transcribe(tmp_path / "talk.mp4", out, cfg)

    assert isinstance(exc.value.__cause__, MemoryError)
    assert not out.exists()


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "CUDA out of memory",
            "Whisper ran out of GPU memory on model 'small'. Try a smaller model",
        ),
        ("out of memory", "Whisper ran out of GPU memory"),
        ("CUDA driver version is insufficient", "Whisper failed to use CUDA."),
        ("no kernel image is available", "Whisper failed to use CUDA."),
        ("unsupported device", "Whisper failed to use CUDA."),
        ("float16 not supported", "Whisper compute type unsupported on this device."),
        ("bad compute type", "Whisper compute type unsupported on this device."),
        ("boom", "Whisper transcription failed: boom"),
    ],
)
def test_error_hint_matches_failure_kind(message, expected, cfg):
    assert tr._whisper_error_hint(RuntimeError(message), cfg).startswith(expected)


def test_error_hint_keeps_the_original_error(cfg):
    assert tr._whisper_error_hint(RuntimeError("CUDA oops"), cfg).endswith(
        "Original error: CUDA oops"
    )


def test_load_words_reads_a_valid_file(tmp_path):
    path = tmp_path / "w.json"
    path.write_text(json.dumps([{"text": "a", "start": 0, "end": 1}]), encoding="utf-8")
    assert tr.load_words(path) == [{"text": "a", "start": 0, "end": 1}]


def test_load_words_rejects_non_list_and_bad_entries(tmp_path):
    path = tmp_path / "w.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="expected a list"):
        tr.load_words(path)
    path.write_text(json.dumps([{"text": "a", "start": "x", "end": 1}]), encoding="utf-8")
    with pytest.raises(ValueError, match="entry 0 needs numeric start and end"):
        tr.load_words(Path(path))
