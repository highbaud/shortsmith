"""Which source words belong to a cut segment: one rule, owned by captions.segment_word_ids."""
from __future__ import annotations

from shortsmith import captions, clean_clips
from shortsmith.config import Config

# 0.641 + (24.157 - 0.641) is one float step below 24.157. A rule that rebuilds the
# segment end from its length would leave out a word that ends exactly at 24.157.
START, END = 0.641, 24.157


def _words() -> list[dict]:
    return [
        {"text": "One", "start": START, "end": 0.941},
        {"text": "middle", "start": 10.0, "end": 10.4},
        {"text": "end.", "start": 23.757, "end": END},
    ]


def test_segment_word_ids_follow_the_cut_order_and_skip_straddling_words() -> None:
    words = [
        {"text": "a", "start": 0.0, "end": 0.5},
        {"text": "straddles", "start": 0.8, "end": 1.2},
        {"text": "b", "start": 5.0, "end": 5.5},
    ]

    assert captions.segment_word_ids(words, [(5.0, 6.0), (0.0, 1.0)]) == [(0, 2), (1, 0)]


def test_a_measured_cut_shorter_than_the_segment_ends_it_early() -> None:
    assert captions.segment_word_ids(_words(), [(START, END)], [20.0]) == [(0, 0), (0, 1)]


def test_slice_keeps_a_word_that_ends_at_the_segment_end() -> None:
    local = captions.slice_words_for_segments(_words(), [(START, END)])

    assert [word["text"] for word in local] == ["One", "middle", "end."]
    assert local[-1]["end"] == round(END - START, 3)


def test_plan_cleaning_keeps_a_word_that_ends_at_the_segment_end() -> None:
    cfg = Config(story_check=False)

    plan = clean_clips.plan_cleaning(_words(), [[START, END]], cfg)

    assert [word["text"] for word in plan["local_words"]] == ["One", "middle", "end."]
    assert plan["retained_segments"][0][0] == START
    assert plan["retained_segments"][-1][1] == END


def test_plan_cleaning_leaves_out_words_past_a_shorter_measured_cut() -> None:
    cfg = Config(story_check=False)

    plan = clean_clips.plan_cleaning(_words(), [[START, END]], cfg, segment_durations=[20.0])

    assert [word["text"] for word in plan["local_words"]] == ["One", "middle"]
    assert plan["retained_segments"][-1][1] == 10.4
