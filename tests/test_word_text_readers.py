"""Transcript words are read through names.word_text, whichever key holds the text."""
from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from shortsmith import captions, names
from shortsmith.find_clips._common import format_transcript
from shortsmith.rendering import add_sfx, source_evidence

ROOT = Path(__file__).resolve().parents[1]
INLINE_FALLBACK = re.compile(r"""\.get\(\s*["']text["']\s*\)\s*or\s*\w+\.get\(\s*["']word["']\s*\)""")

# (file, function) -> why it reads the raw keys and not word_text. Only remove entries.
RAW_KEY_READERS = {
    ("shortsmith/names.py", "word_text"): "the one owner of the two spellings",
    ("shortsmith/align.py", "_valid_alignment"): (
        "rejects text that is not a string; word_text would turn it into one"
    ),
    ("shortsmith/story_review/_source.py", "parse_source"): (
        "rejects text that is not a string; word_text would turn it into one"
    ),
}

READERS: dict[str, Callable[[list], object]] = {
    "group_into_segments": captions.group_into_segments,
    "shift_words_to_zero": lambda words: captions.shift_words_to_zero(words, 0.0),
    "slice_words_for_segments": lambda words: captions.slice_words_for_segments(words, [(0.0, 13.0)]),
    "format_transcript": format_transcript,
    "transcript_text": source_evidence.transcript_text,
    "transcript_digest": source_evidence.transcript_digest,
    "transcript_tokens": source_evidence.transcript_tokens,
}


def _words(key: str) -> list[dict]:
    return [
        {key: " Hello,", "start": 0.0, "end": 0.4},
        {key: "world.", "start": 0.5, "end": 0.9},
        {key: "Again", "start": 12.0, "end": 12.4},
    ]


@pytest.mark.parametrize(("word", "expected"), [
    ({"text": "Hi", "word": "other"}, "Hi"),
    ({"word": "Hi"}, "Hi"),
    ({"text": "", "word": "Hi"}, "Hi"),
    ({"start": 0.0, "end": 0.2}, ""),
    ({"text": 5}, "5"),
])
def test_word_text_reads_either_key_and_prefers_text(word: dict, expected: str) -> None:
    assert names.word_text(word) == expected


@pytest.mark.parametrize("reader", READERS)
def test_reader_gives_the_same_result_for_either_key(reader: str) -> None:
    assert READERS[reader](_words("word")) == READERS[reader](_words("text"))


def test_only_listed_functions_read_the_raw_text_keys() -> None:
    found: set[tuple[str, str]] = set()
    files = [*(ROOT / "shortsmith").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]
    for path in files:
        source = path.read_text(encoding="utf-8")
        lines = {n for n, line in enumerate(source.splitlines(), 1) if INLINE_FALLBACK.search(line)}
        if not lines:
            continue
        functions = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef)]
        for line in lines:
            # The innermost function that holds the line.
            owner = max(
                (f for f in functions if f.lineno <= line <= (f.end_lineno or f.lineno)),
                key=lambda f: f.lineno,
            )
            found.add((path.relative_to(ROOT).as_posix(), owner.name))
    assert found == set(RAW_KEY_READERS)


def test_optional_manifest_words_without_a_path_are_empty() -> None:
    assert add_sfx.load_optional_manifest_words(None) == []


def test_optional_manifest_words_returns_the_saved_words(tmp_path: Path) -> None:
    path = tmp_path / "words.json"
    path.write_text(json.dumps(_words("text")), encoding="utf-8")

    assert add_sfx.load_optional_manifest_words(str(path)) == _words("text")


@pytest.mark.parametrize("payload", [
    '{"text": "hi"}',
    '["hi"]',
    '[{"text": "hi"}]',
    '[{"text": "hi", "start": "0.0", "end": 0.2}]',
    "not json",
])
def test_optional_manifest_words_rejects_words_without_numeric_timing(
    tmp_path: Path, payload: str,
) -> None:
    path = tmp_path / "words.json"
    path.write_text(payload, encoding="utf-8")

    with pytest.raises(ValueError):
        add_sfx.load_optional_manifest_words(str(path))
