"""Tests for cut_clips._snap_boundary — the boundary-condition land mine.

The contract:
  * never return a time inside a word (always a gap midpoint)
  * prefer sentence-end punctuation gaps
  * when prefer_after (end-of-clip), bias toward extending FORWARD to a clean
    sentence end rather than retreating into a mid-thought word gap
"""
from __future__ import annotations

from shortsmith.config import Config
from shortsmith.cut_clips import _snap_boundary


def _words(spec):
    """spec: list of (text, start, end)."""
    return [{"text": t, "start": s, "end": e} for t, s, e in spec]


def test_returns_input_when_too_few_words():
    cfg = Config()
    assert _snap_boundary(5.0, [], cfg, prefer_after=True) == 5.0
    assert _snap_boundary(5.0, _words([("hi", 0, 1)]), cfg, prefer_after=False) == 5.0


def test_snaps_to_sentence_end_gap():
    cfg = Config()
    # "...idea." [big gap] "Next..."  — sentence end at ~2.0
    words = _words([
        ("the", 0.0, 0.3),
        ("idea.", 0.3, 1.0),
        ("Next", 1.6, 2.0),   # 0.6s gap after sentence end
        ("thing", 2.0, 2.4),
    ])
    # Request a cut near 1.1 — should snap to the 1.0->1.6 sentence-end gap (~1.3)
    b = _snap_boundary(1.1, words, cfg, prefer_after=True)
    assert 1.0 <= b <= 1.6


def test_never_lands_inside_a_word():
    cfg = Config()
    words = _words([
        ("alpha", 0.0, 0.5),
        ("beta", 0.55, 1.0),
        ("gamma", 1.05, 1.6),
    ])
    for target in (0.25, 0.7, 1.3):
        b = _snap_boundary(target, words, cfg, prefer_after=True)
        # b must sit in one of the inter-word gaps, never within a word span
        for w in words:
            assert not (w["start"] < b < w["end"]), f"{b} landed inside {w}"


def test_prefer_after_extends_forward_to_sentence_end():
    cfg = Config()
    # Agent picked an end at 1.05 — mid-thought. There's a tiny word gap right
    # before (backward) and a real sentence end ~0.7s forward. prefer_after
    # should choose the forward sentence end.
    words = _words([
        ("we", 0.0, 0.3),
        ("think", 0.32, 0.7),
        ("that", 0.74, 1.0),       # mini gaps, mid-thought
        ("wealth", 1.03, 1.5),
        ("compounds.", 1.5, 2.0),  # sentence end at 2.0
        ("Then", 2.6, 2.9),        # 0.6s gap after the period
    ])
    b = _snap_boundary(1.05, words, cfg, prefer_after=True)
    # Forward sentence-end gap is ~2.3; should be chosen over backward mid gaps.
    assert b > 1.5, f"expected forward extension past the sentence, got {b}"


def test_start_snap_is_symmetric_tight():
    cfg = Config()
    words = _words([
        ("intro.", 0.0, 0.5),
        ("Here", 1.0, 1.3),    # 0.5s gap (sentence end) at ~0.75
        ("we", 1.32, 1.5),
        ("go", 1.52, 1.8),
    ])
    # Start near 0.8 should snap to the 0.5->1.0 sentence gap.
    b = _snap_boundary(0.8, words, cfg, prefer_after=False)
    assert 0.5 <= b <= 1.0


# Pins for the refactor. A 0.5 s base window keeps every distance exact in binary
# floats: start snaps use 0.5 / 1.25 / 2.5; end snaps use 1.5 / 2.5 / 4.0 forward
# and 0.5 / 1.25 / 2.5 backward.
def _cfg():
    return Config(boundary_snap_window=0.5)


def test_recording_edges_are_safe_cuts():
    words = _words([("a", 0.3, 0.8), ("b", 1.0, 1.5), ("c", 2.0, 2.4)])
    assert _snap_boundary(0.5, words, _cfg(), prefer_after=False) == 0.3
    assert _snap_boundary(0.1, words, _cfg(), prefer_after=False) == 0.1
    assert _snap_boundary(2.2, words, _cfg(), prefer_after=True) == 2.4
    assert _snap_boundary(2.6, words, _cfg(), prefer_after=True) == 2.6


def test_gapless_transcript_cuts_at_shared_word_edges():
    words = _words([("a", 0.0, 0.5), ("b", 0.5, 1.0), ("c", 1.0, 1.5), ("d", 1.5, 2.0)])
    assert _snap_boundary(1.125, words, _cfg(), prefer_after=False) == 1.0
    # A tie in tier and distance keeps the earlier edge.
    assert _snap_boundary(1.25, words, _cfg(), prefer_after=False) == 1.0
    # End snaps weight backward edges by 1.3 and forward edges by 0.7.
    assert _snap_boundary(1.125, words, _cfg(), prefer_after=True) == 1.0
    assert _snap_boundary(1.25, words, _cfg(), prefer_after=True) == 1.5


def test_overlapping_words_never_give_a_cut():
    words = _words([("a", 0.0, 1.0), ("b", 0.5, 2.0), ("c", 1.75, 3.0)])
    assert _snap_boundary(1.5, words, _cfg(), prefer_after=False) is None


def test_start_snap_sentence_window_backward_limit():
    words = _words([("one.", 0.0, 1.0), ("two", 1.5, 2.0), ("three", 2.125, 3.0)])
    assert _snap_boundary(1.75, words, _cfg(), prefer_after=False) == 1.25
    assert _snap_boundary(1.875, words, _cfg(), prefer_after=False) == 2.0625


def test_start_snap_sentence_window_forward_limit():
    words = _words([("a", 0.0, 0.5), ("b", 0.625, 1.0), ("c.", 1.125, 2.0), ("d", 2.5, 3.0)])
    assert _snap_boundary(1.75, words, _cfg(), prefer_after=False) == 2.25
    assert _snap_boundary(1.625, words, _cfg(), prefer_after=False) == 1.0625


def test_end_snap_sentence_window_forward_limit():
    words = _words([("x", 0.0, 1.0), ("y", 1.125, 1.5), ("z.", 1.5, 2.75), ("w", 3.25, 4.0)])
    assert _snap_boundary(1.5, words, _cfg(), prefer_after=True) == 3.0
    assert _snap_boundary(1.25, words, _cfg(), prefer_after=True) == 1.0625


def test_end_snap_sentence_window_backward_limit():
    words = _words([("one.", 0.0, 1.0), ("two", 1.5, 2.0), ("three", 2.125, 4.0), ("four", 4.125, 5.0)])
    assert _snap_boundary(1.75, words, _cfg(), prefer_after=True) == 1.25
    assert _snap_boundary(1.875, words, _cfg(), prefer_after=True) == 2.0625


def test_breath_gap_needs_the_sentence_window():
    # 0.375 s gap without punctuation: tier 1 inside 0.5 s, else a plain pause.
    words = _words([("a", 0.0, 1.0), ("b", 1.375, 2.0), ("c", 2.125, 3.0)])
    assert _snap_boundary(1.6875, words, _cfg(), prefer_after=False) == 1.1875
    assert _snap_boundary(1.75, words, _cfg(), prefer_after=False) == 2.0625


def test_wide_window_limits_and_last_resort():
    words = _words([("a", 0.0, 1.0), ("b", 1.0, 7.0), ("c", 7.0, 8.0)])
    # Start snaps: widest window is 2.5 s both ways.
    assert _snap_boundary(3.5, words, _cfg(), prefer_after=False) == 1.0
    assert _snap_boundary(4.5, words, _cfg(), prefer_after=False) == 7.0
    # Outside every window: closest edge anywhere, earlier edge on a tie.
    assert _snap_boundary(4.0, words, _cfg(), prefer_after=False) == 1.0
    assert _snap_boundary(4.25, words, _cfg(), prefer_after=False) == 7.0


def test_end_snap_widest_forward_limit():
    words = _words([("a", 0.0, 1.0), ("b", 1.0, 9.0), ("c", 9.0, 10.0)])
    assert _snap_boundary(5.0, words, _cfg(), prefer_after=True) == 9.0
    # Outside both windows: the last resort takes the closer edge.
    assert _snap_boundary(4.75, words, _cfg(), prefer_after=True) == 1.0


def test_end_snap_widest_backward_limit():
    # A backward pause (tier 4) beats a forward edge (tier 5) only inside 2.5 s.
    words = _words([("a", 0.0, 1.0), ("b", 1.125, 7.0), ("c", 7.0, 8.0)])
    assert _snap_boundary(3.5625, words, _cfg(), prefer_after=True) == 1.0625
    assert _snap_boundary(3.6875, words, _cfg(), prefer_after=True) == 7.0


def test_middle_window_prefers_pause_over_edge():
    # Inside 1.25 s a pause (tier 2) beats a closer zero-gap edge (tier 3).
    words = _words([("a", 0.0, 1.0), ("b", 1.125, 2.0), ("c", 2.0, 3.0)])
    assert _snap_boundary(2.25, words, _cfg(), prefer_after=False) == 1.0625
    # Past 1.25 s the pause drops to tier 4 and the edge in tier 3 wins.
    assert _snap_boundary(2.5, words, _cfg(), prefer_after=False) == 2.0
