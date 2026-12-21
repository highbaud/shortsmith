"""Shared fixtures, constants, and builders for the source_broll test files."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from shortsmith.rendering import source_broll as sb
from shortsmith.rendering import source_capture

PNG = b"\x89PNG\r\n\x1a\noriginal-captured-pixels"
WORDS = [{"word": "Ripple", "start": 2.0, "end": 3.0},
         {"word": "announced", "start": 3.0, "end": 4.0},
         {"word": "payments", "start": 4.0, "end": 5.0}]
GAPS = [(1.0, 6.0)]


@pytest.fixture(autouse=True)
def no_live_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("SHORTSMITH_BROLL_SOURCES", raising=False)
    monkeypatch.delenv("SHORTSMITH_BROLL_OFFLINE", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected live process")))
    monkeypatch.setattr(source_capture, "fetch_public", lambda *a: (_ for _ in ()).throw(AssertionError("unexpected live HTTP")))


def manifest(short: Path, **value: object) -> None:
    (short / sb.MANIFEST).write_text(json.dumps(value), encoding="utf-8")


def claim(value: object) -> dict:
    return {"mainsnak": {"datavalue": {"value": value}}}


def entity(name: str, **claims: list) -> dict:
    return {"labels": {"en": {"value": name}}, "claims": claims}


def routes(monkeypatch: pytest.MonkeyPatch, values: dict[str, object]) -> list[str]:
    calls = []

    def fetch(url: str) -> tuple[bytes, str, str]:
        calls.append(url)
        for needle, value in values.items():
            if needle in url:
                if isinstance(value, tuple):
                    return value
                return json.dumps(value).encode(), "application/json", url
        raise ValueError("No matching source route: " + url)

    monkeypatch.setattr(source_capture, "fetch_public", fetch)
    return calls


def capture(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    calls = []

    def write(url: str, dest: Path, **kwargs: object) -> Path:
        calls.append((url, kwargs))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(PNG)
        return dest

    monkeypatch.setattr(source_capture, "download_image", write)
    monkeypatch.setattr(source_capture, "capture_page", write)
    return calls


def official(monkeypatch: pytest.MonkeyPatch, *, page: str = "", final: str = "https://ripple.com/news/release") -> list[str]:
    page = page or ('<link rel="canonical" href="https://ripple.com/news/release">'
                    '<meta property="article:published_time" content="2026-10-12T10:00:00Z">'
                    '<meta property="og:image" content="https://cdn.ripple.com/payments.png">'
                    '<article>Ripple announced payments.</article>')
    return routes(monkeypatch, {
        "wbgetentities": {"entities": {"Q1": entity("Ripple", P856=[claim("https://ripple.com/")])}},
        "/news/release": (page.encode(), "text/html", final),
    })


def item(kind: str = "press", **kwargs: object) -> dict:
    return {"kind": kind, "query": "Ripple announced payments",
            "entity_name": "Ripple", "qid": "Q1",
            "url": "https://ripple.com/news/release", "quote": "Ripple announced payments.", **kwargs}
