"""Pins for find_clips._common.normalize_clips: drop rules, segments, slugs."""

from __future__ import annotations

from shortsmith.find_clips._common import normalize_clips

WORDS = [{"text": "w", "start": 0.0, "end": 200.0}]


def _kept(clips):
    return [(c["start"], c["end"]) for c in normalize_clips(clips, WORDS)]


def test_timing_limits_on_both_sides():
    assert _kept([{"start": 10, "end": 10}]) == []
    assert _kept([{"start": 190, "end": 201.0}]) == [(190.0, 201.0)]
    assert _kept([{"start": 190, "end": 201.25}]) == []
    assert _kept([{"start": 10, "end": 15.0}]) == [(10.0, 15.0)]
    assert _kept([{"start": 10, "end": 14.75}]) == []
    assert _kept([{"start": 10, "end": 190.0}]) == [(10.0, 190.0)]
    assert _kept([{"start": 10, "end": 190.25}]) == []


def test_segments_keep_only_valid_pairs():
    clip = {
        "start": 0,
        "end": 20,
        "segments": [{"start": 1, "end": 3}, [5, 4], [1], [], None, ["6", 9]],
    }
    assert normalize_clips([clip], WORDS)[0]["segments"] == [[1.0, 3.0], [6.0, 9.0]]


def test_segments_fall_back_to_the_clip_span():
    for segments in (None, [], [[5, 4]]):
        clip = {"start": 0, "end": 20, "segments": segments}
        assert normalize_clips([clip], WORDS)[0]["segments"] == [[0.0, 20.0]]


def test_bad_segment_value_drops_the_clip():
    assert _kept([{"start": 0, "end": 20, "segments": [["x", 3]]}]) == []


def test_slug_sources_and_fallbacks():
    clips = [
        {"start": 0, "end": 10, "slug": "My Clip! Now", "hook_text": "ignored"},
        {"start": 0, "end": 10, "hook_text": "Hook Text"},
        {"start": 0, "end": 10},
        {"start": 0, "end": 10, "slug": "!!!"},
        {"start": 0, "end": 10, "slug": "a" * 50},
    ]
    slugs = {c["slug"] for c in normalize_clips(clips, WORDS)}
    assert slugs == {"my-clip-now", "hook-text", "clip-3", "clip-4", "a" * 40}


def test_defaults_bad_entries_and_final_order():
    clips = [
        "not a clip",
        {"end": 20},
        {"start": 0, "end": 30, "viral_score": 3},
        {"start": 40, "end": 45, "viral_score": 9},
    ]
    out = normalize_clips(clips, WORDS)
    assert [(c["rank"], c["start"], c["viral_score"]) for c in out] == [(1, 40.0, 9), (2, 0.0, 3)]
    assert (out[0]["hook_start"], out[0]["hook_end"]) == (40.0, 45.0)
    assert (out[1]["hook_start"], out[1]["hook_end"]) == (0.0, 10.0)
    assert out[1]["slug"] == "clip-3"


def test_default_viral_score():
    assert normalize_clips([{"start": 0, "end": 10}], WORDS)[0]["viral_score"] == 5
