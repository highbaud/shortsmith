"""Pins for clean_clips._filler_cuts: padding, clamps, and multi-word phrases."""

from __future__ import annotations

from shortsmith.clean_clips import _filler_cuts
from shortsmith.config import Config


def _words(spec):
    return [{"text": t, "start": s, "end": e} for t, s, e in spec]


WORDS = _words(
    [
        ("Um,", 0.5, 0.75),
        ("so", 1.0, 1.5),
        ("you", 2.0, 2.25),
        ("know", 2.25, 2.5),
        ("it", 3.0, 3.5),
        ("uh", 3.75, 4.0),
    ]
)


def test_pads_single_and_phrase_fillers():
    cfg = Config(fillers=["um", "you know", "uh"], filler_pad_seconds=0.125)
    assert _filler_cuts(WORDS, cfg) == [(0.375, 0.875), (1.875, 2.625), (3.625, 4.125)]


def test_pad_is_clamped_to_neighbor_words_and_recording_edges():
    cfg = Config(fillers=["um", "you know", "uh"], filler_pad_seconds=0.5)
    # First word clamps to 0.0; the last word may run 1 s past its end.
    assert _filler_cuts(WORDS, cfg) == [(0.0, 1.0), (1.5, 3.0), (3.5, 4.5)]


def test_phrase_consumes_its_words():
    cfg = Config(fillers=["you know", "know"], filler_pad_seconds=0.0)
    assert _filler_cuts(WORDS, cfg) == [(2.0, 2.5)]


def test_phrase_at_the_end_and_incomplete_phrase():
    words = _words([("so", 0.0, 0.5), ("you", 1.0, 1.25), ("know", 1.25, 1.5)])
    cfg = Config(fillers=["you know"], filler_pad_seconds=0.75)
    assert _filler_cuts(words, cfg) == [(0.5, 2.25)]
    assert _filler_cuts(words[:2], cfg) == []
    assert _filler_cuts(_words([("you", 0.0, 0.5), ("see", 0.5, 1.0)]), cfg) == []


def test_empty_cut_after_overlap_is_skipped():
    words = _words(
        [
            ("a", 0.0, 2.0),
            ("um", 1.0, 1.5),
            ("b", 2.5, 3.0),
            ("c", 3.0, 5.0),
            ("you", 3.5, 4.0),
            ("know", 4.0, 4.5),
            ("d", 5.5, 6.0),
        ]
    )
    cfg = Config(fillers=["um", "you know"], filler_pad_seconds=0.0)
    assert _filler_cuts(words, cfg) == []


def test_longest_phrase_wins_when_phrases_share_a_start():
    # The phrase order used to follow set iteration, so this cut changed with the hash seed.
    words = _words([("you", 0.0, 0.5), ("know", 1.0, 1.5), ("what", 2.0, 2.5), ("then", 3.0, 3.5)])
    cfg = Config(fillers=["you know", "you know what"], filler_pad_seconds=0.0)
    assert _filler_cuts(words, cfg) == [(0.0, 2.5)]
