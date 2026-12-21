"""Cached source slides, provenance ledger, and offline reuse rules."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from _source_broll_support import (  # noqa: F401
    GAPS,
    PNG,
    WORDS,
    capture,
    item,
    manifest,
    no_live_providers,
    official,
)

from shortsmith.rendering import source_broll as sb


@pytest.mark.parametrize("kind", ["press", "images"])
def test_original_official_source_produces_local_attributed_slide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    manifest(tmp_path, enabled=[kind], items=[item(kind)])
    official(monkeypatch)
    captures = capture(monkeypatch)
    slides = sb.generate(tmp_path, WORDS, GAPS)
    assert len(slides) == 1
    slide = slides[0]
    assert (slide["type"], slide["source_kind"], slide["start"], slide["end"]) == ("image", kind, 2.0, 5.5)
    assert slide["src"].startswith("assets/broll/sources/")
    assert slide["source_url"] == "https://ripple.com/news/release"
    assert slide["provenance"]["date"] == "2026-10-12T10:00:00Z"
    assert slide["provenance"]["asset_sha256"] == hashlib.sha256(PNG).hexdigest()
    assert captures[0][0] == ("https://ripple.com/news/release" if kind == "press" else "https://cdn.ripple.com/payments.png")
    (tmp_path / "assets" / "words.json").write_text(json.dumps(WORDS))
    assert sb.filter_slides(slides, tmp_path) == slides
    saved = json.loads((tmp_path / sb.PROVENANCE).read_text())
    assert saved["assets"][0]["slide"] == slide


def test_cached_sources_filter_off_while_legacy_and_manual_remain(tmp_path: Path) -> None:
    legacy = [{"type": "stat"}, {"type": "image", "src": "manual.png"}]
    slides = legacy + [{"source_kind": "press"}, {"source_kind": "unknown"}]
    assert sb.filter_slides(slides, tmp_path, sources="off") == legacy
    assert sb.filter_slides(slides, tmp_path, sources="all") == legacy


def test_modified_cache_is_not_rendered_or_reused_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch)
    capture(monkeypatch)
    slides = sb.generate(tmp_path, WORDS, GAPS)
    (tmp_path / "assets" / "words.json").write_text(json.dumps(WORDS))
    (tmp_path / slides[0]["src"]).write_bytes(PNG + b"changed")
    assert sb.filter_slides(slides, tmp_path) == []
    monkeypatch.setenv("SHORTSMITH_BROLL_OFFLINE", "1")
    assert sb.generate(tmp_path, WORDS, GAPS) == []
    assert "changed since verification" in (tmp_path / sb.REVIEW).read_text()


def test_offline_reuses_only_matching_transcript_verified_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    calls = official(monkeypatch)
    captures = capture(monkeypatch)
    first = sb.generate(tmp_path, WORDS, GAPS)
    count = len(calls), len(captures)
    monkeypatch.setenv("SHORTSMITH_BROLL_OFFLINE", "true")
    assert sb.generate(tmp_path, WORDS, GAPS) == first
    assert (len(calls), len(captures)) == count
    assert sb.generate(tmp_path, [*WORDS, {"word": "changed", "start": 5, "end": 6}], GAPS) == []


def test_cached_source_cannot_escape_project_root(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.png"
    outside.write_bytes(PNG)
    slide = {"type": "image", "source_kind": "press", "src": "../outside.png",
             "source_url": "https://ripple.com/news/release", "source_label": "Ripple",
             "provenance": {"verified": True, "asset_sha256": hashlib.sha256(PNG).hexdigest()}}
    assert sb.filter_slides([slide], tmp_path, sources="press") == []


@pytest.mark.parametrize("change", ["text", "times", "ledger", "missing transcript"])
def test_cached_source_filter_requires_current_transcript_and_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch)
    capture(monkeypatch)
    slides = sb.generate(tmp_path, WORDS, GAPS)
    words_path = tmp_path / "assets" / "words.json"
    words_path.write_text(json.dumps(WORDS))
    assert sb.filter_slides(slides, tmp_path) == slides
    if change == "text":
        words_path.write_text(json.dumps([{**word, "word": "charity"} for word in WORDS]))
    elif change == "times":
        words_path.write_text(json.dumps([{**word, "start": word["start"] + 10, "end": word["end"] + 10} for word in WORDS]))
    elif change == "ledger":
        (tmp_path / sb.PROVENANCE).unlink()
    else:
        words_path.unlink()
    assert sb.filter_slides(slides, tmp_path) == []
