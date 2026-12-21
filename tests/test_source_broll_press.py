"""Official press and image candidate verification, timing, and slide placement."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from _source_broll_support import (  # noqa: F401
    GAPS,
    WORDS,
    capture,
    claim,
    entity,
    item,
    manifest,
    no_live_providers,
    official,
    routes,
)

from shortsmith.rendering import broll_assets, source_capture
from shortsmith.rendering import source_broll as sb


@pytest.mark.parametrize("overrides", [
    {"url": "https://ripple.com.attacker.test/news/release"},
    {"official_domain": "attacker.test"},
    {"quote": "invented source words"},
    {"date": "2020-01-01"},
    {"query": "not in transcript"},
    {"start": float("nan"), "end": 4},
    {"start": 10, "end": 12},
])
def test_unverified_candidates_are_reviewed_without_a_slide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(**overrides)])
    official(monkeypatch)
    captures = capture(monkeypatch)
    assert sb.generate(tmp_path, WORDS, GAPS) == []
    assert not captures
    assert json.loads((tmp_path / sb.REVIEW).read_text())["items"][-1]["status"] == "skipped"


@pytest.mark.parametrize("page,final", [
    ('<article>Ripple announced payments.</article>', "https://ripple.com/news/release"),
    ('<link rel="canonical" href="https://ripple.com/news/other"><article>Ripple announced payments.</article>', "https://ripple.com/news/release"),
    ('<link rel="canonical" href="https://attacker.test/news/release"><article>Ripple announced payments.</article>', "https://attacker.test/news/release"),
    ('<link rel="canonical" href="https://ripple.com/news/release"><script>Ripple announced payments.</script>', "https://ripple.com/news/release"),
])
def test_canonical_redirect_and_visible_text_are_required(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page: str, final: str) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch, page=page, final=final)
    assert sb.generate(tmp_path, WORDS, GAPS) == []


def test_image_must_be_bound_to_verified_original_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["images"], items=[item("images", image_url="https://images.test/unrelated.png")])
    official(monkeypatch)
    assert sb.generate(tmp_path, WORDS, GAPS) == []


def test_verified_source_takes_priority_over_a_generic_logo_at_the_same_mention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from shortsmith.rendering import gen_broll

    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "words.json").write_text(json.dumps(WORDS), encoding="utf-8")
    (tmp_path / "meta.json").write_text(
        json.dumps({"_shortsmith": {"duration": 8}}), encoding="utf-8")
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch)
    capture(monkeypatch)
    cache = tmp_path / "http-cache"
    cache.mkdir()
    monkeypatch.setattr(broll_assets, '_CACHE_DIR', cache)
    key = hashlib.sha1(b"https://cdn.simpleicons.org/ripple").hexdigest()
    (cache / key).write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><title>Ripple</title></svg>')
    result = gen_broll.generate(tmp_path, heuristic=True, cap=6, dry_run=False)
    slides = json.loads(result.read_text(encoding="utf-8"))
    assert [slide["source_kind"] for slide in slides] == ["press"]


def test_event_query_can_differ_from_the_official_entity_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(query="announced payments", entity_name="Ripple")])
    official(monkeypatch)
    capture(monkeypatch)
    slide = sb.generate(tmp_path, WORDS, GAPS)[0]
    assert (slide["start"], slide["end"]) == (2.5, 6.0)
    assert slide["date"] == "2026-10-12T10:00:00Z"


def test_cutaway_uses_existing_short_duration_in_a_long_free_gap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch)
    capture(monkeypatch)
    slide = sb.generate(tmp_path, WORDS, [(0, 90)])[0]
    assert (slide["start"], slide["end"]) == (2.0, 5.5)


def test_explicit_time_must_overlap_real_mention_even_in_same_gap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(start=50, end=55)])
    official(monkeypatch)
    capture(monkeypatch)
    assert sb.generate(tmp_path, WORDS, [(0, 90)]) == []
    assert "do not overlap" in (tmp_path / sb.REVIEW).read_text()


def test_absent_entity_name_cannot_bind_unrelated_organization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(entity_name="Other Company")])
    official(monkeypatch)
    assert sb.generate(tmp_path, WORDS, GAPS) == []


def test_explicit_valid_timing_is_kept_inside_gap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(start=2, end=4)])
    official(monkeypatch)
    capture(monkeypatch)
    slide = sb.generate(tmp_path, WORDS, GAPS)[0]
    assert (slide["start"], slide["end"]) == (2.0, 4.0)


def test_original_capture_failure_is_reviewed_without_a_fake_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch)

    def unavailable(*args: object, **kwargs: object) -> Path:
        raise RuntimeError("Original page cannot render")

    monkeypatch.setattr(source_capture, "capture_page", unavailable)
    assert sb.generate(tmp_path, WORDS, GAPS) == []
    assert "Original page cannot render" in (tmp_path / sb.REVIEW).read_text()


@pytest.mark.parametrize("query", ["Ripple", "Ripple announced", "the announcement", "press release"])
def test_press_entity_and_generic_anchors_cannot_verify_a_wrong_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str) -> None:
    words = [{"text": "Ripple announced payments and the announcement was a press release", "start": 2, "end": 4}]
    manifest(tmp_path, enabled=["press"], items=[item(query=query, quote="Ripple funded a charity concert.")])
    page = ('<link rel="canonical" href="https://ripple.com/news/release">'
            '<article>Ripple funded a charity concert. The announcement was a press release.</article>')
    official(monkeypatch, page=page)
    captures = capture(monkeypatch)
    assert sb.generate(tmp_path, words, GAPS) == []
    assert not captures
    assert "concrete event subject" in (tmp_path / sb.REVIEW).read_text()


def test_source_anchor_requires_whole_words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    words = [{"text": "Ripple pay", "start": 2, "end": 4}]
    manifest(tmp_path, enabled=["press"], items=[item(query="Ripple pay", quote="Ripple announced payments.")])
    official(monkeypatch)
    assert sb.generate(tmp_path, words, GAPS) == []


def test_overlay_title_is_verified_query_instead_of_model_claim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(title="Ripple bought the Moon")])
    official(monkeypatch)
    capture(monkeypatch)
    assert sb.generate(tmp_path, WORDS, GAPS)[0]["title"] == "Ripple announced payments"


@pytest.mark.parametrize("official_url,candidate_url", [
    ("https://sites.google.com/view/ripple-company", "https://sites.google.com/view/impostor/news/release"),
    ("https://shared.test/news?company=ripple", "https://shared.test/news?company=impostor"),
    ("https://shared.test/news?company=ripple", "https://shared.test/news?company=ripple&company=impostor"),
    ("https://shared.test/news?company=", "https://shared.test/news?company=impostor"),
    ("https://ripple.com", "https://members.ripple.com/news/release"),
    ("https://sites.google.com/view/ripple-company", "https://sites.google.com/view/ripple-company/%252e%252e/impostor/news/release"),
])
def test_official_identity_keeps_tenant_path_and_query_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, official_url: str, candidate_url: str) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(url=candidate_url)])
    routes(monkeypatch, {"wbgetentities": {"entities": {"Q1": entity("Ripple", P856=[claim(official_url)])}}})
    assert sb.generate(tmp_path, WORDS, GAPS) == []
    assert "not on the entity" in (tmp_path / sb.REVIEW).read_text()


def test_different_canonical_query_cannot_bind_another_article(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(url="https://ripple.com/news/release?id=2")])
    page = ('<link rel="canonical" href="https://ripple.com/news/release?id=1">'
            '<article>Ripple announced payments.</article>')
    official(monkeypatch, page=page, final="https://ripple.com/news/release?id=2")
    assert sb.generate(tmp_path, WORDS, GAPS) == []


def test_source_query_must_be_in_the_captured_quote_not_navigation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item(quote="Ripple funded a charity concert.")])
    page = ('<link rel="canonical" href="https://ripple.com/news/release">'
            '<nav>Ripple announced payments.</nav><article>Ripple funded a charity concert.</article>')
    official(monkeypatch, page=page)
    assert sb.generate(tmp_path, WORDS, GAPS) == []


def test_official_root_website_needs_no_trailing_slash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch)
    page_fetch = source_capture.fetch_public

    def fetch(url: str) -> tuple[bytes, str, str]:
        if "wbgetentities" in url:
            return json.dumps({"entities": {"Q1": entity("Ripple", P856=[claim("https://ripple.com")])}}).encode(), "application/json", url
        return page_fetch(url)

    monkeypatch.setattr(source_capture, "fetch_public", fetch)
    capture(monkeypatch)
    assert len(sb.generate(tmp_path, WORDS, GAPS)) == 1
