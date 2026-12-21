"""Direct checks of official-source resolution, with HTTP and capture stubbed."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from shortsmith.rendering import source_capture, source_resolution

PAGE_URL = "https://source.test/news/release"
WORDS = [
    {"text": token, "start": 2 + i / 4, "end": 2 + (i + 1) / 4}
    for i, token in enumerate("Ripple announced payments".split())
]
PAGE = (
    '<link rel="canonical" href="https://source.test/news/release">'
    '<meta property="article:published_time" content="2026-10-12T10:00:00Z">'
    '<meta property="og:image" content="/reference.png">'
    '<img src="/inline.png"><article>Ripple announced payments.</article>'
)


def _entity(label: str = "Ripple", *, aliases: tuple[str, ...] = (), **claims: list) -> dict:
    return {
        "labels": {"en": {"value": label}},
        "aliases": {"en": [{"value": alias} for alias in aliases]},
        "claims": {
            key: [{"mainsnak": {"datavalue": {"value": value}}} for value in values]
            for key, values in claims.items()
        },
    }


def _official_entity(**kwargs: object) -> dict:
    return _entity(P856=["http://source.test/"], **kwargs)  # type: ignore[arg-type]


def _stub(
    monkeypatch: pytest.MonkeyPatch,
    entities: dict,
    *,
    page: str = PAGE,
    final: str = PAGE_URL,
    content_type: str = "text/html; charset=utf-8",
    search: list[str] = (),
) -> list[tuple[str, str, dict]]:
    captured: list[tuple[str, str, dict]] = []

    def fetch(url: str) -> tuple[bytes, str, str]:
        if "wbsearchentities" in url:
            body = {"search": [{"id": qid} for qid in search]}
            return json.dumps(body).encode(), "application/json", url
        if "wbgetentities" in url:
            return json.dumps({"entities": entities}).encode(), "application/json", url
        assert url == PAGE_URL
        return page.encode(), content_type, final

    def record(kind: str) -> Callable[..., Path]:
        def write(url: str, dest: Path, **kwargs: object) -> Path:
            captured.append((kind, url, kwargs))
            return dest

        return write

    monkeypatch.setattr(source_capture, "fetch_public", fetch)
    monkeypatch.setattr(source_capture, "capture_page", record("page"))
    monkeypatch.setattr(source_capture, "download_image", record("image"))
    return captured


def _item(kind: str = "press", **overrides: object) -> dict:
    return {
        "kind": kind,
        "query": "Ripple announced payments",
        "entity_name": "Ripple",
        "qid": "Q1",
        "url": PAGE_URL,
        "quote": "Ripple announced payments.",
        **overrides,
    }


def _resolve(item: dict, tmp_path: Path) -> dict:
    return source_resolution.resolve_official_source(item, tmp_path / "s.png", WORDS, (2.0, 3.0))


def test_page_parser_keeps_visible_text_and_link_evidence() -> None:
    page = source_resolution._Page()
    page.feed(
        '<meta name="date" content="2026-01-02"><meta content="orphan">'
        '<meta property="og:image">'
        '<link rel="alternate canonical" href="/c"><link rel="license" href="/l">'
        '<link rel="stylesheet" href="/s.css"><img src="/a.png"><img alt="x">'
        "<script>hidden<style>deeper</style>still hidden</script>"
        "<template>tpl</template><p>shown</p></noscript><b>after</b>"
    )
    assert page.meta == {"date": "2026-01-02", "": "orphan", "og:image": ""}
    assert (page.canonical, page.license, page.images) == ("/c", "/l", ["/a.png"])
    assert "".join(page.text) == "shownafter"


def test_official_press_source_resolves_with_page_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _stub(monkeypatch, {"Q1": _official_entity(aliases=("Ripple Labs",))})
    result = _resolve(_item(date="2026-10", official_domain="www.source.test"), tmp_path)
    assert captured == [("page", PAGE_URL, {"quote": "Ripple announced payments."})]
    assert result == {
        "path": tmp_path / "s.png",
        "source_url": PAGE_URL,
        "source_label": "Ripple",
        "qid": "Q1",
        "evidence": "Wikidata P856, same-site final/canonical URL, source text",
        "image_url": "",
        "date": "2026-10-12T10:00:00Z",
        "context_anchor": result["context_anchor"],
        "context_quote": "Ripple announced payments.",
        "entity_names": ["Ripple", "Ripple Labs"],
        "license": "Not specified by source",
        "license_basis": "unknown",
    }
    assert result["context_anchor"]


@pytest.mark.parametrize(
    ("overrides", "image"),
    [
        ({}, "https://source.test/reference.png"),
        ({"image_url": "https://source.test/inline.png"}, "https://source.test/inline.png"),
    ],
)
def test_official_image_source_binds_page_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict,
    image: str,
) -> None:
    captured = _stub(monkeypatch, {"Q1": _official_entity()})
    result = _resolve(_item("images", **overrides), tmp_path)
    assert captured == [("image", image, {})]
    assert result["image_url"] == image


@pytest.mark.parametrize(
    ("page_license", "item_license", "license", "basis"),
    [
        ('<link rel="license" href="https://cc.test/by">', "CC0", "https://cc.test/by", "source"),
        ("", "CC0", "CC0", "user supplied"),
    ],
)
def test_official_source_license_basis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    page_license: str,
    item_license: str,
    license: str,
    basis: str,
) -> None:
    _stub(monkeypatch, {"Q1": _official_entity()}, page=PAGE + page_license)
    result = _resolve(_item(license=item_license), tmp_path)
    assert (result["license"], result["license_basis"]) == (license, basis)


@pytest.mark.parametrize(
    ("overrides", "stub", "message"),
    [
        ({"query": "Ripple announcement"}, {}, "concrete event subject"),
        ({"url": "https://other.test/news/release"}, {}, "official website"),
        ({"official_domain": "other.test"}, {}, "official website"),
        ({}, {"final": "https://other.test/news/release"}, "redirected away or is not HTML"),
        ({}, {"content_type": "application/json"}, "redirected away or is not HTML"),
        ({}, {"page": "<article>Ripple announced payments.</article>"}, "same-site canonical"),
        (
            {},
            {
                "page": PAGE.replace(
                    'href="https://source.test/news/release"',
                    'href="https://other.test/news/release"',
                )
            },
            "same-site canonical",
        ),
        ({}, {"page": PAGE.replace("news/release", "news/other", 1)}, "different page"),
        ({"quote": "Ripple announced payroll."}, {}, "claimed source text"),
        ({"date": "2025"}, {}, "date is absent or differs"),
        ({"date": "2026"}, {"page": PAGE.replace("article:published_time", "x")}, "date is absent"),
        ({"image_url": "https://images.test/other.png"}, {"kind": "images"}, "not bound"),
        ({}, {"kind": "images", "page": PAGE.replace("og:image", "x")}, "not bound"),
    ],
)
def test_official_source_rejections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict,
    stub: dict,
    message: str,
) -> None:
    kind = stub.pop("kind", "press")
    captured = _stub(monkeypatch, {"Q1": _official_entity()}, **stub)
    with pytest.raises(ValueError, match=message):
        _resolve(_item(kind, **overrides), tmp_path)
    assert captured == []


def test_press_source_needs_a_press_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    final = "https://source.test/about/2026"
    page = PAGE.replace(PAGE_URL, final)
    captured = _stub(monkeypatch, {"Q1": _official_entity()}, page=page, final=final)
    with pytest.raises(ValueError, match="press/news release"):
        _resolve(_item(), tmp_path)
    assert captured == []


@pytest.mark.parametrize("qid", ["Q0", "q1", "Q1x", 5])
def test_wikidata_entity_rejects_invalid_qid(monkeypatch: pytest.MonkeyPatch, qid: object) -> None:
    _stub(monkeypatch, {})
    with pytest.raises(ValueError, match="Invalid Wikidata QID"):
        source_resolution.resolve_wikidata_entity({"query": "Ripple", "qid": qid})


@pytest.mark.parametrize(
    ("entities", "place", "expected"),
    [
        ({"Q1": _official_entity(), "Q2": _entity("Other", P856=["https://o.test/"])}, False, "Q1"),
        ({"Q1": _entity(P856=["https://o.test/"]), "Q2": _entity()}, False, "Q1"),
        ({"Q1": _entity(aliases=("Ripple",), P625=["x"]), "Q2": _entity()}, True, "Q1"),
        ({"Q1": _entity(P625=["x"]), "Q2": _entity(P625=["x"], P31=["Q5"])}, True, "Q1"),
    ],
)
def test_wikidata_entity_picks_the_single_matching_kind(
    monkeypatch: pytest.MonkeyPatch,
    entities: dict,
    place: bool,
    expected: str,
) -> None:
    _stub(monkeypatch, entities, search=list(entities))
    qid, _ = source_resolution.resolve_wikidata_entity({"query": "Ripple"}, place=place)
    assert qid == expected


@pytest.mark.parametrize(
    ("entities", "place"),
    [
        ({"Q1": _entity(), "Q2": _entity("Other", P856=["https://o.test/"])}, False),
        ({"Q1": _official_entity(), "Q2": _official_entity()}, False),
        ({"Q1": _entity(P625=["x"], P31=["Q5"])}, True),
    ],
)
def test_wikidata_entity_rejects_missing_or_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
    entities: dict,
    place: bool,
) -> None:
    _stub(monkeypatch, entities, search=list(entities))
    with pytest.raises(ValueError, match="missing or ambiguous"):
        source_resolution.resolve_wikidata_entity({"query": "Ripple"}, place=place)
