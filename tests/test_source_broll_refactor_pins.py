"""Pin the accept and reject sides of source b-roll decisions."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from shortsmith.rendering import source_broll as sb
from shortsmith.rendering import source_evidence as se

PNG = b"\x89PNG\r\n\x1a\n" + b"pin"


def _words(text: str) -> list[dict]:
    return [{"text": w, "start": float(i), "end": float(i + 1)} for i, w in enumerate(text.split())]


# --- should_retry -----------------------------------------------------------


def _write_review(tmp_path: Path, review: object) -> None:
    (tmp_path / sb.REVIEW).write_text(json.dumps(review))


def _review(*items: object, offline: bool = False) -> dict:
    return {"version": 1, "offline": offline, "items": list(items)}


def _skip(**fields: object) -> dict:
    return {"status": "skipped", "reason": "x", **fields}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SHORTSMITH_BROLL_OFFLINE", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_retry_never_when_nothing_enabled_or_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert sb.should_retry(tmp_path, frozenset()) is False
    for value in ("1", "TRUE", "yes", "On"):
        monkeypatch.setenv("SHORTSMITH_BROLL_OFFLINE", value)
        assert sb.should_retry(tmp_path, frozenset({"press"})) is False
    monkeypatch.setenv("SHORTSMITH_BROLL_OFFLINE", "0")
    assert sb.should_retry(tmp_path, frozenset({"press"})) is True


@pytest.mark.parametrize(
    "review",
    [
        [],
        {"version": 2, "items": []},
        {"version": 1, "items": "no"},
        {"version": 1},
        _review(offline=True),
        _review("not a dict"),
    ],
)
def test_retry_when_review_is_unreadable_or_incomplete(tmp_path: Path, review: object) -> None:
    _write_review(tmp_path, review)
    assert sb.should_retry(tmp_path, frozenset({"press"})) is True


def test_retry_when_review_missing_or_not_json(tmp_path: Path) -> None:
    assert sb.should_retry(tmp_path, frozenset({"press"})) is True
    (tmp_path / sb.REVIEW).write_text("{")
    assert sb.should_retry(tmp_path, frozenset({"press"})) is True


@pytest.mark.parametrize(
    ("item", "enabled", "key", "expected"),
    [
        ({"status": "rights review"}, {"press"}, False, False),
        (_skip(stage="web discovery"), {"press"}, False, True),
        (_skip(stage="web discovery"), {"tweets"}, False, False),
        (_skip(stage="X discovery"), {"press"}, False, False),
        (_skip(stage="X discovery"), {"tweets"}, False, True),
        (
            _skip(stage="web discovery", reason="ANTHROPIC_API_KEY is not set"),
            {"press"},
            False,
            False,
        ),
        (
            _skip(stage="web discovery", reason="ANTHROPIC_API_KEY is not set"),
            {"press"},
            True,
            True,
        ),
        (_skip(retry_when="web available", kinds=["press"]), {"press"}, False, False),
        (_skip(retry_when="web available", kinds=["press"]), {"press"}, True, True),
        (_skip(retry_when="online", kinds=["press"]), {"press"}, False, True),
        (_skip(retry_when="online", kinds=["tweets"]), {"press"}, False, False),
        (_skip(retry_when="manual", kinds=["press"]), {"press"}, True, False),
        (_skip(stage="other"), {"press"}, True, False),
        (_skip(), {"press"}, True, False),
    ],
)
def test_retry_decision_per_skipped_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    item: dict,
    enabled: set[str],
    key: bool,
    expected: bool,
) -> None:
    if key:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    _write_review(tmp_path, _review(item))
    assert sb.should_retry(tmp_path, frozenset(enabled)) is expected


def test_retry_false_for_complete_review_and_true_on_bad_kinds(tmp_path: Path) -> None:
    _write_review(tmp_path, _review())
    assert sb.should_retry(tmp_path, frozenset({"press"})) is False
    _write_review(tmp_path, _review(_skip(kinds=5)))
    assert sb.should_retry(tmp_path, frozenset({"press"})) is True


# --- _validated_cached_slide -----------------------------------------------


def _slide(kind: str = "tweets", **provenance: object) -> dict:
    return {
        "type": "image",
        "source_kind": kind,
        "src": "a.png",
        "source_url": "https://x.example/1",
        "source_label": "X",
        "provenance": {"verified": True, **provenance},
    }


def _record(tmp_path: Path, slide: dict, data: bytes = PNG) -> dict:
    (tmp_path / "a.png").write_bytes(data)
    return {"slide": slide, "sha256": hashlib.sha256(PNG).hexdigest()}


def test_cached_slide_accepts_valid_unofficial_kinds(tmp_path: Path) -> None:
    for kind in ("tweets", "places"):
        slide = _slide(kind)
        assert sb._validated_cached_slide(_record(tmp_path, slide), tmp_path) == slide


@pytest.mark.parametrize("kind", ["press", "images"])
def test_cached_official_slide_needs_full_proof(tmp_path: Path, kind: str) -> None:
    proof = {"context_anchor": "a", "context_quote": "q", "entity_names": ["Acme"]}
    slide = _slide(kind, **proof)
    assert sb._validated_cached_slide(_record(tmp_path, slide), tmp_path) == slide
    for bad in (
        {"context_anchor": ""},
        {"context_anchor": None},
        {"context_quote": 5},
        {"entity_names": "Acme"},
        {"entity_names": []},
        {"entity_names": ["Acme", 3]},
        {"entity_names": ["Acme", ""]},
    ):
        slide = _slide(kind, **{**proof, **bad})
        with pytest.raises(ValueError, match="needs current subject/claim verification"):
            sb._validated_cached_slide(_record(tmp_path, slide), tmp_path)
    slide = _slide(kind, context_anchor="a", entity_names=["Acme"])
    with pytest.raises(ValueError, match="needs current subject/claim verification"):
        sb._validated_cached_slide(_record(tmp_path, slide), tmp_path)
    # An empty quote string is still a string.
    slide = _slide(kind, **{**proof, "context_quote": ""})
    assert sb._validated_cached_slide(_record(tmp_path, slide), tmp_path) == slide


def test_cached_slide_rejects_bad_files(tmp_path: Path) -> None:
    missing = "Cached source file is missing or outside the project"
    slide = _slide()
    record = {"slide": slide, "sha256": "0" * 64}
    with pytest.raises(ValueError, match=missing):
        sb._validated_cached_slide(record, tmp_path)
    with pytest.raises(ValueError, match=missing):
        sb._validated_cached_slide(_record(tmp_path, slide, b"not an image"), tmp_path)
    inner = tmp_path / "inner"
    inner.mkdir()
    (tmp_path / "out.png").write_bytes(PNG)
    outside = {**slide, "src": "../out.png"}
    record = {"slide": outside, "sha256": hashlib.sha256(PNG).hexdigest()}
    with pytest.raises(ValueError, match=missing):
        sb._validated_cached_slide(record, inner)
    record = _record(tmp_path, slide)
    record["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="changed since verification"):
        sb._validated_cached_slide(record, tmp_path)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"source_kind": "blog"}, "no verification evidence"),
        ({"provenance": {"verified": "yes"}}, "no verification evidence"),
        ({"provenance": {}}, "no verification evidence"),
        ({"type": "video"}, "missing its original attribution"),
        ({"source_url": ""}, "missing its original attribution"),
        ({"source_label": ""}, "missing its original attribution"),
    ],
)
def test_cached_slide_rejects_weak_metadata(tmp_path: Path, change: dict, message: str) -> None:
    slide = {**_slide(), **change}
    with pytest.raises(ValueError, match=message):
        sb._validated_cached_slide(_record(tmp_path, slide), tmp_path)


# --- source_evidence.resolve_source_timing ----------------------------------

W = _words("OpenAI launched GPT today")  # OpenAI is the mention at (0, 1)


def test_timing_default_fits_cutaway_inside_gap() -> None:
    assert se.resolve_source_timing({"query": "OpenAI"}, W, [(0.0, 10.0)]) == (0.0, 3.5)
    assert se.resolve_source_timing({"query": "OpenAI"}, W, [(0.5, 2.0)]) == (0.5, 2.0)
    # The gap edges are inclusive; the first matching gap wins.
    assert se.resolve_source_timing({"query": "OpenAI"}, W, [(0.5, 3.0)]) == (0.5, 3.0)
    assert se.resolve_source_timing({"query": "OpenAI"}, W, [(9, 10), (0.0, 0.5)]) == (0.0, 0.5)


def test_timing_explicit_is_clipped_to_gap() -> None:
    item = {"query": "OpenAI", "start": 0.0, "end": 1.0}
    assert se.resolve_source_timing(item, W, [(0.2, 5.0)]) == (0.2, 1.0)


@pytest.mark.parametrize(
    ("item", "gaps", "message"),
    [
        ({"query": "Anthropic"}, [(0, 9)], "query does not occur in the transcript"),
        ({"query": ""}, [(0, 9)], "query does not occur in the transcript"),
        ({"query": "OpenAI", "entity_name": "Acme"}, [(0, 9)], "entity_name does not occur"),
        ({"query": "OpenAI", "entity_name": ""}, [(0, 9)], "entity_name does not occur"),
        ({"query": "OpenAI"}, [(5, 9)], "source mention has no free gap"),
        ({"query": "OpenAI"}, [], "source mention has no free gap"),
        ({"query": "OpenAI", "start": 2.0, "end": 3.0}, [(0, 9)], "do not overlap the transcript"),
        ({"query": "OpenAI", "start": 0.5, "end": 0.5}, [(0, 9)], "must be finite, nonnegative"),
        ({"query": "OpenAI", "start": -1.0, "end": 0.5}, [(0, 9)], "must be finite, nonnegative"),
        ({"query": "OpenAI", "start": 0.5, "end": float("inf")}, [(0, 9)], "must be finite"),
        ({"query": "OpenAI", "start": 0.9, "end": 5.0}, [(1.0, 6.0)], "Final source times"),
    ],
)
def test_timing_rejects(item: dict, gaps: list, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        se.resolve_source_timing(item, W, gaps)


def test_timing_start_without_end_raises_key_error() -> None:
    with pytest.raises(KeyError):
        se.resolve_source_timing({"query": "OpenAI", "start": 0.0}, W, [(0, 9)])


# --- source_evidence.validate_claim_anchor ----------------------------------

ENT = "_source_entity_"
NAMES = ["OpenAI"]
GROUND = "not grounded at the selected transcript mention"


def _anchor(item: dict, quote: str, text: str, timing: tuple, names: list = NAMES) -> str:
    return se.validate_claim_anchor(item, quote, names, _words(text), timing)


def test_anchor_accepts_grounded_claim() -> None:
    item = {"kind": "press", "query": "launched GPT"}
    got = _anchor(item, "OpenAI launched GPT yesterday", "OpenAI launched GPT today", (1, 3))
    assert got == f"{ENT} launched gpt"
    item = {"kind": "press", "query": "OpenAI launched GPT"}
    got = _anchor(item, "OpenAI launched GPT", "OpenAI launched GPT today", (0, 3))
    assert got == f"{ENT} launched gpt"
    item = {"kind": "press", "query": "launched GPT"}
    got = _anchor(item, "OpenAI has just launched GPT", "OpenAI has just launched GPT", (3, 5))
    assert got == f"{ENT} has just launched gpt"


def test_anchor_entity_only_image_is_a_reference() -> None:
    item = {"kind": "images", "query": "OpenAI"}
    assert _anchor(item, "OpenAI", "OpenAI today", (0, 1)) == ENT
    with pytest.raises(ValueError, match=GROUND):
        _anchor({**item, "kind": "press"}, "OpenAI", "OpenAI today", (0, 1))


@pytest.mark.parametrize(
    "quote", ["Anthropic launched GPT", "launched GPT OpenAI", "OpenAI and launched GPT", ""]
)
def test_anchor_rejects_quote_without_subject_claim(quote: str) -> None:
    item = {"kind": "press", "query": "launched GPT"}
    with pytest.raises(ValueError, match=GROUND):
        _anchor(item, quote, "OpenAI launched GPT today", (1, 3))


def test_anchor_rejects_clause_change() -> None:
    item = {"kind": "press", "query": "launched GPT but"}
    with pytest.raises(ValueError, match="crosses different clauses"):
        _anchor(item, "OpenAI launched GPT but", "OpenAI launched GPT but", (1, 4))


def test_anchor_must_sit_at_the_selected_mention() -> None:
    text = "OpenAI launched GPT Anthropic launched GPT"
    quote = "OpenAI launched GPT"
    first = {"kind": "press", "query": "launched GPT"}
    assert _anchor(first, quote, text, (4, 6)) == f"{ENT} launched gpt"
    second = {**first, "start": 4.0, "end": 6.0}
    with pytest.raises(ValueError, match=GROUND):
        _anchor(second, quote, text, (4, 6))
    assert _anchor(second, quote, text, (1, 3), ["OpenAI", "Anthropic"]) == f"{ENT} launched gpt"
    both = ["OpenAI", "Anthropic"]
    assert _anchor(second, quote, text, (4, 6), both) == f"{ENT} launched gpt"
