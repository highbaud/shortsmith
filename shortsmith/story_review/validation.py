"""Check the language model's JSON review answer against the source evidence."""

from __future__ import annotations

import re

from ..records import ClipSpec, ReviewIssue, StoryReview, TranscriptWord
from ._source import (
    ClipSegment,
    Sentence,
    Word,
    join_text,
    omitted_context,
    parse_segments,
    parse_source,
    parse_time,
)

_LEXICAL_WORD = re.compile(r"\w+(?:['\u2019]\w+)*")
_DECISIONS = {"pass", "reject", "needs_review"}
_ISSUE_TYPES = {"missing_setup", "weak_ending", "changed_meaning"}


def _quote_words(quote: object, words: tuple[Word, ...]) -> tuple[Word, ...] | None:
    """Match exact text on lexical word edges, never a substring of a word."""
    if not isinstance(quote, str) or not quote.strip() or quote != quote.strip():
        return None
    if not _LEXICAL_WORD.search(quote):
        return None
    text = join_text(words)
    tokens = tuple(_LEXICAL_WORD.finditer(text))
    offset = 0
    spans = []
    for word in words:
        spans.append((offset, offset + len(word.text), word))
        offset += len(word.text) + 1
    for match in re.finditer(re.escape(quote), text):
        if any(
            token.start() < match.start() < token.end() or token.start() < match.end() < token.end()
            for token in tokens
        ):
            continue
        return tuple(
            word for start, end, word in spans if start < match.end() and end > match.start()
        )
    return None


def _index(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _check_quote_times(raw: dict, prefix: str, words: tuple[Word, ...]) -> None:
    for field, expected in ((f"{prefix}_start", words[0].start), (f"{prefix}_end", words[-1].end)):
        if field in raw and parse_time(raw[field], field) != expected:
            raise ValueError(f"{field} does not match quoted source words")


_ISSUE_REQUIRED = frozenset({
    "type",
    "explanation",
    "segment_id",
    "selected_quote",
    "context_quote",
    "context_sentence_id",
})


def _issue_header(raw: object, segments: tuple[ClipSegment, ...]) -> tuple[dict, str, str, int]:
    if not isinstance(raw, dict):
        raise ValueError("issue must be an object")
    if _ISSUE_REQUIRED - raw.keys():
        missing = ", ".join(sorted(_ISSUE_REQUIRED - raw.keys()))
        raise ValueError(f"issue is missing fields: {missing}")
    kind = raw.get("type")
    if not isinstance(kind, str) or kind not in _ISSUE_TYPES:
        raise ValueError("issue has an unknown type")
    explanation = raw.get("explanation")
    if not isinstance(explanation, str) or not explanation.strip():
        raise ValueError("issue requires an explanation")
    segment_id = _index(raw.get("segment_id"))
    if segment_id is None or segment_id >= len(segments):
        raise ValueError("issue has an unknown segment_id")
    return raw, kind, explanation, segment_id


def _validate_issue(
    raw: object,
    segments: tuple[ClipSegment, ...],
    source: tuple[Word, ...],
    sentences: tuple[Sentence, ...],
) -> ReviewIssue:
    raw, kind, explanation, segment_id = _issue_header(raw, segments)
    segment = segments[segment_id]
    selected = _quote_words(raw.get("selected_quote"), segment.words)
    if not selected:
        raise ValueError("selected_quote must match whole retained words within the cited segment")
    if raw.get("context_quote") == "" and raw.get("context_sentence_id") is None:
        return _recording_boundary_issue(
            raw, kind, explanation, segment_id, selected, segments, source
        )
    context_id = _index(raw.get("context_sentence_id"))
    for side, sentence, words in omitted_context(segment, segments, source, sentences):
        context = _quote_words(raw.get("context_quote"), words)
        if (
            sentence.sentence_id == context_id
            and context
            and _touches_boundary_sentence(selected, segment, side, sentences)
        ):
            return _evidenced_issue(raw, kind, explanation, segment_id, side, selected, context)
    raise ValueError(
        "context_quote must match whole omitted words local to the cited segment and sentence"
    )


def _touches_boundary_sentence(
    selected: tuple[Word, ...],
    segment: ClipSegment,
    side: str,
    sentences: tuple[Sentence, ...],
) -> bool:
    boundary = segment.words[0 if side == "before" else -1].word_id
    sentence = next(
        part for part in sentences if part.words[0].word_id <= boundary <= part.words[-1].word_id
    )
    return any(
        sentence.words[0].word_id <= word.word_id <= sentence.words[-1].word_id for word in selected
    )


def _recording_boundary_issue(
    raw: dict,
    kind: str,
    explanation: str,
    segment_id: int,
    selected: tuple[Word, ...],
    segments: tuple[ClipSegment, ...],
    source: tuple[Word, ...],
) -> ReviewIssue:
    at_start = segment_id == 0 and selected[0].word_id == source[0].word_id
    at_end = segment_id == len(segments) - 1 and selected[-1].word_id == source[-1].word_id
    if not ((kind == "missing_setup" and at_start) or (kind == "weak_ending" and at_end)):
        raise ValueError("empty context is valid only for setup/ending at a recording boundary")
    _check_quote_times(raw, "selected", selected)
    if any(raw.get(field) is not None for field in ("context_start", "context_end")):
        raise ValueError("recording-boundary context timestamps must be null or absent")
    result: ReviewIssue = {
        "type": kind,
        "explanation": explanation.strip(),
        "segment_id": segment_id,
        "selected_quote": raw["selected_quote"],
        "selected_start": selected[0].start,
        "selected_end": selected[-1].end,
        "context_quote": "",
        "context_sentence_id": None,
        "context_start": None,
        "context_end": None,
        "side": "recording_start" if kind == "missing_setup" else "recording_end",
    }
    if "suggestion" in raw:
        if not isinstance(raw["suggestion"], str):
            raise ValueError("issue suggestion must be text")
        result["suggestion"] = raw["suggestion"].strip()
    return result


def _evidenced_issue(
    raw: dict,
    kind: str,
    explanation: str,
    segment_id: int,
    side: str,
    selected: tuple[Word, ...],
    context: tuple[Word, ...],
) -> ReviewIssue:
    _check_quote_times(raw, "selected", selected)
    _check_quote_times(raw, "context", context)
    result: ReviewIssue = {
        "type": kind,
        "explanation": explanation.strip(),
        "segment_id": segment_id,
        "selected_quote": raw["selected_quote"],
        "selected_start": selected[0].start,
        "selected_end": selected[-1].end,
        "context_quote": raw["context_quote"],
        "context_sentence_id": raw["context_sentence_id"],
        "context_start": context[0].start,
        "context_end": context[-1].end,
        "side": side,
    }
    if "suggestion" in raw:
        if not isinstance(raw["suggestion"], str):
            raise ValueError("issue suggestion must be text")
        result["suggestion"] = raw["suggestion"].strip()
    return result


def _normalize_review(
    raw: dict,
    segments: tuple[ClipSegment, ...],
    source: tuple[Word, ...],
    sentences: tuple[Sentence, ...],
) -> tuple[str, str, list[ReviewIssue], list[str]]:
    errors = []
    decision = raw.get("decision")
    if not isinstance(decision, str) or decision not in _DECISIONS:
        errors.append("review has an unknown decision")
    reason = raw.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        errors.append("review requires a reason")
        reason = ""
    raw_issues = raw.get("issues")
    if not isinstance(raw_issues, list):
        errors.append("review issues must be a list")
        raw_issues = []
    issues = _validate_issues(raw_issues, segments, source, sentences, errors)
    if decision == "pass" and raw_issues:
        errors.append("pass has unresolved issues")
    if decision == "reject" and not issues:
        errors.append("reject requires a valid source-evidenced issue")
    verdict = decision if not errors and isinstance(decision, str) else "needs_review"
    return verdict, reason.strip(), issues, errors


def _validate_issues(
    raw_issues: list,
    segments: tuple[ClipSegment, ...],
    source: tuple[Word, ...],
    sentences: tuple[Sentence, ...],
    errors: list[str],
) -> list[ReviewIssue]:
    """Valid issues; each rejected one appends `issue N: reason` to `errors`."""
    issues: list[ReviewIssue] = []
    for index, issue in enumerate(raw_issues):
        try:
            issues.append(_validate_issue(issue, segments, source, sentences))
        except ValueError as exc:
            errors.append(f"issue {index}: {exc}")
    return issues


def _review_groups(raw: object, count: int) -> tuple[dict[int, list[dict]], list[str]]:
    if not isinstance(raw, list):
        return {}, ["model response must be a list of clip reviews"]
    groups: dict[int, list[dict]] = {}
    errors = []
    for index, review in enumerate(raw):
        clip_id = _index(review.get("clip_id")) if isinstance(review, dict) else None
        if clip_id is None or clip_id >= count:
            errors.append(f"review {index} has a malformed or unknown clip_id")
        else:
            groups.setdefault(clip_id, []).append(review)
    return groups, errors


def validate_reviews(
    raw: object, clips: list[ClipSpec], words: list[TranscriptWord],
) -> list[StoryReview]:
    """Return one fresh report per clip; malformed evidence cannot pass or reject.

    Unknown/unassignable reviews make the batch uncertain. Missing and duplicate
    reviews affect their corresponding clips. Input and model objects are untouched.
    """
    if not isinstance(clips, list):
        raise ValueError("clips must be a list")
    groups, batch_errors = _review_groups(raw, len(clips))
    try:
        source, sentences = parse_source(words)
    except ValueError as exc:
        source, sentences = (), ()
        batch_errors = [*batch_errors, f"invalid source transcript: {exc}"]
    reports: list[StoryReview] = []
    for clip_id, clip in enumerate(clips):
        errors = list(batch_errors)
        issues: list[ReviewIssue]
        decision, reason, issues = "needs_review", "", []
        try:
            segments = parse_segments(clip, source)
        except ValueError as exc:
            errors.append(f"invalid clip: {exc}")
            segments = ()
        reviews = groups.get(clip_id, [])
        if len(reviews) != 1:
            errors.append("missing clip review" if not reviews else "duplicate clip reviews")
        elif segments:
            decision, reason, issues, review_errors = _normalize_review(
                reviews[0],
                segments,
                source,
                sentences,
            )
            errors.extend(review_errors)
        reports.append(
            {
                "clip_id": clip_id,
                "decision": "needs_review" if errors else decision,
                "reason": reason,
                "issues": issues,
                "validation_errors": errors,
            }
        )
    return reports
