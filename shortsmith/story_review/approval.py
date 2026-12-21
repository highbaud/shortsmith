"""Bind a passing review to its source and cuts, and check cut timing."""

from __future__ import annotations

import hashlib
import json

from ..records import Segment, TranscriptWord
from ._source import parse_range, parse_segments, parse_source, parse_time


def source_digest(words: list[TranscriptWord]) -> str:
    """Hash normalized spoken text and source timings, excluding extra metadata."""
    source, _ = parse_source(words)
    canonical = json.dumps(
        [{"text": word.text, "start": word.start, "end": word.end} for word in source],
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def retained_speech_digest(words: list[TranscriptWord], segments: list[Segment]) -> str:
    """Bind approval to retained source words in their final playback order."""
    source, _ = parse_source(words)
    selected = parse_segments({"segments": segments}, source) if segments else ()
    canonical = json.dumps(
        [[word.word_id, word.text, word.start, word.end]
         for segment in selected for word in segment.words],
        ensure_ascii=False, allow_nan=False, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def matches_approval(
    review: object,
    words: list[TranscriptWord],
    segments: list[Segment],
    retained_segments: list[Segment],
    seam_xfade_seconds: float | None,
) -> bool:
    """True when a stored passing review still covers these cuts and this speech."""
    return (
        isinstance(review, dict)
        and review.get("decision") == "pass"
        and review.get("reviewed_segments") == segments
        and review.get("reviewed_seam_xfade_seconds") == seam_xfade_seconds
        and review.get("source_digest") == source_digest(words)
        and review.get("retained_speech_digest") == retained_speech_digest(words, retained_segments)
    )


def require_valid_timing(words: list[TranscriptWord], segments: list[Segment]) -> None:
    """Validate cut times without requiring usable story evidence."""
    if not isinstance(words, list):
        raise ValueError("source transcript must be a list of timed words")
    previous_start = None
    for index, word in enumerate(words):
        if not isinstance(word, dict):
            raise ValueError(f"source word {index} must be an object")
        start = parse_time(word.get("start"), f"source word {index} start")
        end = parse_time(word.get("end"), f"source word {index} end")
        if end < start or (previous_start is not None and start < previous_start):
            raise ValueError(f"source word {index} has inverted or unordered timestamps")
        previous_start = start
    for index, raw in enumerate(segments):
        parse_range(raw, f"segment {index}")


def require_safe_boundaries(words: list[TranscriptWord], segments: list[Segment]) -> None:
    """Refuse partial audible words before deriving fully omitted evidence."""
    source, _ = parse_source(words)
    for index, raw in enumerate(segments):
        start, end = parse_range(raw, f"segment {index}")
        if any(word.start < boundary < word.end
               for boundary in (start, end) for word in source):
            raise ValueError(
                f"Segment {index}: a cut boundary crosses a spoken word. "
                "Adjust the cuts to whole-word boundaries and run again from step 3."
            )
