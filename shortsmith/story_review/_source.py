"""Parse timed source words and clip cuts into the model the review code shares."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass

from ..records import TranscriptWord

_SENTENCE_END = re.compile(r"[.!?][\"'\u2019\u201d)\]}]*$")


@dataclass(frozen=True)
class Word:
    word_id: int
    text: str
    start: float
    end: float


@dataclass(frozen=True)
class Sentence:
    sentence_id: int
    words: tuple[Word, ...]

    def payload(self) -> dict[str, str | int | float]:
        return {
            "sentence_id": self.sentence_id,
            "start": self.words[0].start,
            "end": self.words[-1].end,
            "text": join_text(self.words),
        }


@dataclass(frozen=True)
class ClipSegment:
    segment_id: int
    start: float
    end: float
    words: tuple[Word, ...]
    partial: tuple[Word, ...]


def join_text(words: tuple[Word, ...]) -> str:
    return " ".join(word.text for word in words)


def parse_time(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{field} must be a finite nonnegative number")
    try:
        number = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be a finite nonnegative number") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{field} must be a finite nonnegative number")
    return number


def parse_source(words: list[TranscriptWord]) -> tuple[tuple[Word, ...], tuple[Sentence, ...]]:
    if not isinstance(words, list):
        raise ValueError("source transcript must be a list of timed words")
    source: list[Word] = []
    sentences: list[Sentence] = []
    current: list[Word] = []
    for index, raw in enumerate(words):
        if not isinstance(raw, dict):
            raise ValueError(f"source word {index} must be an object")
        # Raw keys on purpose: names.word_text would turn text that is not a string into one.
        text = raw.get("text") or raw.get("word")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"source word {index} must contain spoken text")
        start = parse_time(raw.get("start"), f"source word {index} start")
        end = parse_time(raw.get("end"), f"source word {index} end")
        if end < start or (source and start < source[-1].start):
            raise ValueError(f"source word {index} has inverted or unordered timestamps")
        word = Word(index, " ".join(text.split()), start, end)
        source.append(word)
        current.append(word)
        if _SENTENCE_END.search(word.text):
            sentences.append(Sentence(len(sentences), tuple(current)))
            current = []
    if current:
        sentences.append(Sentence(len(sentences), tuple(current)))
    return tuple(source), tuple(sentences)


def parse_range(raw: object, field: str) -> tuple[float, float]:
    if isinstance(raw, dict):
        raw = [raw.get("start"), raw.get("end")]
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ValueError(f"{field} must contain start and end")
    start, end = parse_time(raw[0], f"{field} start"), parse_time(raw[1], f"{field} end")
    if end <= start:
        raise ValueError(f"{field} end must be greater than start")
    return start, end


def parse_segments(clip: Mapping[str, object], source: tuple[Word, ...]) -> tuple[ClipSegment, ...]:
    if not isinstance(clip, dict):
        raise ValueError("clip must be an object")
    if "start" in clip or "end" in clip:
        parse_range([clip.get("start"), clip.get("end")], "clip")
    ranges = clip.get("segments", [[clip.get("start"), clip.get("end")]])
    if not isinstance(ranges, list) or not ranges:
        raise ValueError("clip segments must be a nonempty list")
    segments: list[ClipSegment] = []
    for index, raw in enumerate(ranges):
        start, end = parse_range(raw, f"segment {index}")
        selected = tuple(word for word in source if word.start >= start and word.end <= end)
        if not selected:
            raise ValueError(f"segment {index} contains no complete spoken words")
        partial = tuple(
            word
            for word in source
            if word.start < end and word.end > start and word not in selected
        )
        segments.append(ClipSegment(index, start, end, selected, partial))
    return tuple(segments)


def omitted_context(
    segment: ClipSegment,
    segments: tuple[ClipSegment, ...],
    source: tuple[Word, ...],
    sentences: tuple[Sentence, ...],
) -> list[tuple[str, Sentence, tuple[Word, ...]]]:
    """Nearest omitted source sentence fragment touching each segment boundary.

    A source sentence is the structural boundary, not an arbitrary time window.
    Stop at any word audible elsewhere in this clip, including partial words.
    """
    audible = {word.word_id for part in segments for word in (*part.words, *part.partial)}
    sentence_for = {word.word_id: sentence for sentence in sentences for word in sentence.words}
    contexts = []
    for side, index, direction in (
        ("before", segment.words[0].word_id - 1, -1),
        ("after", segment.words[-1].word_id + 1, 1),
    ):
        if not 0 <= index < len(source) or index in audible:
            continue
        sentence = sentence_for[index]
        omitted: list[Word] = []
        while 0 <= index < len(source) and index not in audible:
            if sentence_for[index].sentence_id != sentence.sentence_id:
                break
            omitted.append(source[index])
            index += direction
        contexts.append((side, sentence, tuple(sorted(omitted, key=lambda word: word.word_id))))
    return contexts
