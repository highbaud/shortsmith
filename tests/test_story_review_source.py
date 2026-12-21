"""Direct tests for the pure parsing helpers in shortsmith.story_review._source."""

from __future__ import annotations

import pytest

from shortsmith.story_review._source import (
    Word,
    join_text,
    omitted_context,
    parse_range,
    parse_segments,
    parse_source,
    parse_time,
)

TIME_MSG = "{} must be a finite nonnegative number"


def timed(*texts: str) -> list[dict]:
    """Word i spans [i, i + 0.5]."""
    return [{"text": t, "start": float(i), "end": i + 0.5} for i, t in enumerate(texts)]


def ids(words) -> tuple[int, ...]:
    return tuple(w.word_id for w in words)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(1.5, 1.5), (2, 2.0), (0, 0.0), ("3.25", 3.25)],
)
def test_parse_time_accepts_numbers_and_numeric_strings(value, expected) -> None:
    assert parse_time(value, "t") == expected


@pytest.mark.parametrize(
    "value",
    [True, None, [1], {}, "abc", "", "nan", "inf", -1, "-0.5", float("inf"), float("nan"), 10**400],
)
def test_parse_time_rejects_non_finite_negative_and_wrong_kinds(value) -> None:
    with pytest.raises(ValueError, match=TIME_MSG.format("my field")):
        parse_time(value, "my field")


@pytest.mark.parametrize("raw", [[1, 2], (1, 2), {"start": 1, "end": 2}, ["1", "2"]])
def test_parse_range_accepts_pair_tuple_object_and_strings(raw) -> None:
    assert parse_range(raw, "r") == (1.0, 2.0)


@pytest.mark.parametrize("raw", [[1], [1, 2, 3], None, "ab", 5])
def test_parse_range_rejects_wrong_shape(raw) -> None:
    with pytest.raises(ValueError, match="^r must contain start and end$"):
        parse_range(raw, "r")


@pytest.mark.parametrize(("raw", "part"), [([None, 2], "start"), ({"start": 1}, "end")])
def test_parse_range_names_the_bad_bound(raw, part) -> None:
    with pytest.raises(ValueError, match=f"^r {part} must be a finite nonnegative number$"):
        parse_range(raw, "r")


@pytest.mark.parametrize("raw", [[2, 2], [3, 2]])
def test_parse_range_requires_end_after_start(raw) -> None:
    with pytest.raises(ValueError, match="^r end must be greater than start$"):
        parse_range(raw, "r")


def test_parse_source_splits_sentences_at_end_marks_with_zero_based_ids() -> None:
    words, sentences = parse_source(timed("Hi", "there.", "Ok?", "Yes", "!"))
    assert ids(words) == (0, 1, 2, 3, 4)
    assert [(s.sentence_id, ids(s.words)) for s in sentences] == [
        (0, (0, 1)),
        (1, (2,)),
        (2, (3, 4)),
    ]


@pytest.mark.parametrize("closer", ['."', ".'", ".\u201d", ".\u2019", ".)", ".]", ".}", '.")'])
def test_parse_source_keeps_closing_quote_or_bracket_in_the_sentence(closer) -> None:
    _, sentences = parse_source(timed("He", "left" + closer, "Then"))
    assert [ids(s.words) for s in sentences] == [(0, 1), (2,)]


def test_parse_source_last_sentence_without_end_mark_is_kept() -> None:
    _, sentences = parse_source(timed("One.", "Two", "three"))
    assert [ids(s.words) for s in sentences] == [(0,), (1, 2)]


def test_parse_source_mark_inside_a_word_does_not_end_a_sentence() -> None:
    _, sentences = parse_source(timed("U.S.A", "rules"))
    assert len(sentences) == 1


def test_parse_source_empty_list_has_no_words_or_sentences() -> None:
    assert parse_source([]) == ((), ())


def test_parse_source_uses_word_key_and_collapses_whitespace() -> None:
    words, _ = parse_source([{"word": "  big \n dog ", "start": 1, "end": 2}])
    assert words == (Word(0, "big dog", 1.0, 2.0),)


def test_parse_source_sentence_payload_spans_first_start_to_last_end() -> None:
    _, sentences = parse_source(timed("A", "b."))
    assert sentences[0].payload() == {"sentence_id": 0, "start": 0.0, "end": 1.5, "text": "A b."}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("words", "source transcript must be a list of timed words"),
        ([{"text": "a", "start": 0, "end": 1}, "x"], "source word 1 must be an object"),
        ([{"text": "  ", "start": 0, "end": 1}], "source word 0 must contain spoken text"),
        ([{"start": 0, "end": 1}], "source word 0 must contain spoken text"),
        ([{"text": 5, "start": 0, "end": 1}], "source word 0 must contain spoken text"),
        ([{"text": "a", "end": 1}], TIME_MSG.format("source word 0 start")),
        ([{"text": "a", "start": 0, "end": -1}], TIME_MSG.format("source word 0 end")),
        (
            [{"text": "a", "start": 2, "end": 1}],
            "source word 0 has inverted or unordered timestamps",
        ),
        (
            [{"text": "a", "start": 2, "end": 3}, {"text": "b", "start": 1, "end": 4}],
            "source word 1 has inverted or unordered timestamps",
        ),
    ],
)
def test_parse_source_rejects_bad_input_with_exact_message(raw, message) -> None:
    with pytest.raises(ValueError, match=f"^{message}$"):
        parse_source(raw)


def test_parse_source_allows_a_word_starting_at_the_previous_start() -> None:
    words, _ = parse_source(
        [{"text": "a", "start": 1, "end": 2}, {"text": "b", "start": 1, "end": 1.5}]
    )
    assert ids(words) == (0, 1)


SRC = parse_source(timed("a", "b", "c", "d", "e", "f"))[0]


def test_parse_segments_single_clip_range_selects_complete_words() -> None:
    (seg,) = parse_segments({"start": 1, "end": 3.5}, SRC)
    assert (seg.segment_id, seg.start, seg.end) == (0, 1.0, 3.5)
    assert ids(seg.words) == (1, 2, 3)
    assert seg.partial == ()


def test_parse_segments_keep_playback_order_not_source_order() -> None:
    first, second = parse_segments({"segments": [[4, 5], [0, 1]]}, SRC)
    assert (first.segment_id, ids(first.words)) == (0, (4,))
    assert (second.segment_id, ids(second.words)) == (1, (0,))


def test_parse_segments_cut_through_a_word_marks_it_partial() -> None:
    (seg,) = parse_segments({"segments": [[0.25, 2.25]]}, SRC)
    assert ids(seg.words) == (1,)
    assert ids(seg.partial) == (0, 2)


def test_parse_segments_range_without_complete_word_is_rejected() -> None:
    with pytest.raises(ValueError, match="^segment 1 contains no complete spoken words$"):
        parse_segments({"segments": [[0, 1], [0.6, 0.9]]}, SRC)


@pytest.mark.parametrize(
    ("clip", "message"),
    [
        ([], "clip must be an object"),
        ({"segments": []}, "clip segments must be a nonempty list"),
        ({"segments": "0-1"}, "clip segments must be a nonempty list"),
        ({"segments": [[0, 1], [2]]}, "segment 1 must contain start and end"),
        ({"segments": [[2, 1]]}, "segment 0 end must be greater than start"),
        ({}, TIME_MSG.format("segment 0 start")),
        ({"start": 2, "end": 2}, "clip end must be greater than start"),
        ({"start": 1}, TIME_MSG.format("clip end")),
        # A clip-level range is checked whenever it is present, even with valid segments.
        ({"start": 3, "end": 1, "segments": [[0, 1]]}, "clip end must be greater than start"),
    ],
)
def test_parse_segments_rejects_bad_clips_with_exact_message(clip, message) -> None:
    with pytest.raises(ValueError, match=f"^{message}$"):
        parse_segments(clip, SRC)


# Sentences: [0,1] [2,3,4] [5,6]
WORDS, SENTENCES = parse_source(timed("A1", "A2.", "B1", "B2", "B3.", "C1", "C2."))


def contexts(clip: dict) -> list[tuple[str, int, tuple[int, ...]]]:
    segs = parse_segments(clip, WORDS)
    return [
        [
            (side, s.sentence_id, ids(ws))
            for side, s, ws in omitted_context(seg, segs, WORDS, SENTENCES)
        ]
        for seg in segs
    ][0]


def test_omitted_context_returns_side_sentence_and_words_cut_from_that_sentence() -> None:
    assert contexts({"start": 3, "end": 3.5}) == [("before", 1, (2,)), ("after", 1, (4,))]


def test_omitted_context_stops_at_the_sentence_boundary() -> None:
    assert contexts({"start": 2, "end": 4.5}) == [("before", 0, (0, 1)), ("after", 2, (5, 6))]


def test_omitted_context_is_empty_when_the_clip_covers_the_whole_source() -> None:
    assert contexts({"start": 0, "end": 6.5}) == []


def test_omitted_context_skips_the_start_side_at_the_source_start() -> None:
    assert contexts({"start": 0, "end": 3.5}) == [("after", 1, (4,))]


def test_omitted_context_skips_a_side_touching_another_segment() -> None:
    segs = parse_segments({"segments": [[1, 1.5], [2, 2.5]]}, WORDS)
    first = omitted_context(segs[0], segs, WORDS, SENTENCES)
    assert [(side, ids(ws)) for side, _, ws in first] == [("before", (0,))]


def test_omitted_context_stops_before_words_audible_in_another_segment() -> None:
    segs = parse_segments({"segments": [[2, 2.5], [4, 4.5]]}, WORDS)
    between = omitted_context(segs[0], segs, WORDS, SENTENCES)
    assert [(side, ids(ws)) for side, _, ws in between] == [("before", (0, 1)), ("after", (3,))]


def test_omitted_context_treats_partial_words_as_audible() -> None:
    # Range ends mid-word 4, so word 4 is partial and cannot count as omitted.
    assert contexts({"start": 3, "end": 4.25}) == [("before", 1, (2,))]


def test_join_text_joins_word_text_with_single_spaces() -> None:
    assert join_text((Word(0, "big", 0, 1), Word(1, "dog.", 1, 2))) == "big dog."


def test_join_text_of_no_words_is_empty() -> None:
    assert join_text(()) == ""
