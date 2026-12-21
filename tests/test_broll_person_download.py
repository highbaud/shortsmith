"""The Wikidata download path of broll_assets._download_person, network faked."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from shortsmith.rendering import broll_assets
from shortsmith.rendering.person_photos import Candidate, Identity

PHOTO = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 800, 600)
IDENTITY = Identity(qid="Q1", label="Jane Doe", description="banker", pinned=True)


@pytest.fixture
def people(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "people"
    root.mkdir()
    monkeypatch.setattr(broll_assets, "PEOPLE_DIR", root)
    monkeypatch.setattr(broll_assets, "PEOPLE_MANIFEST", root / "people.json")
    monkeypatch.setattr(broll_assets, "MANUAL_DIR", root / "manual")
    return root


@pytest.fixture
def out_dir(tmp_path: Path) -> Path:
    out = tmp_path / "short" / "assets" / "broll"
    out.mkdir(parents=True)
    return out


def _serve(
    monkeypatch: pytest.MonkeyPatch, identity, candidates, pages: dict[str, bytes]
) -> list[str]:
    fetched: list[str] = []

    def fake_get(url: str) -> bytes | None:
        fetched.append(url)
        return pages.get(url)

    monkeypatch.setattr(broll_assets, "_http_get", fake_get)
    monkeypatch.setattr(
        broll_assets.person_photos,
        "resolve_photo_candidates",
        lambda fetch, name, role, seed: (identity, candidates),
    )
    return fetched


def test_first_usable_candidate_replaces_a_stale_cached_format(
    people: Path, out_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (people / "janedoe.jpg").write_bytes(b"stale")
    cands = [
        Candidate(title="Broken.png", origin="P18", url="u-bad", score=30),
        Candidate(title="Jane Doe.png", origin="depicts", url="u-good", score=12),
    ]
    fetched = _serve(monkeypatch, IDENTITY, cands, {"u-bad": b"<html>", "u-good": PHOTO})

    src = broll_assets._download_person("Jane Doe", out_dir, fresh=True)

    assert src == "assets/broll/person-janedoe.png"
    assert fetched == ["u-bad", "u-good"]
    assert sorted(p.name for p in people.iterdir()) == ["janedoe.png", "people.json"]
    assert (out_dir / "person-janedoe.png").read_bytes() == PHOTO
    assert json.loads((people / "people.json").read_text(encoding="utf-8"))["Jane Doe"] == {
        "qid": "Q1",
        "label": "Jane Doe",
        "description": "banker",
        "commons_file": "Jane Doe.png",
        "origin": "depicts",
        "score": 12,
        "cached_as": "janedoe.png",
    }


def test_cached_photo_is_reused_without_resolving(
    people: Path, out_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (people / "janedoe.jpg").write_bytes(b"cached")
    monkeypatch.setattr(
        broll_assets.person_photos,
        "resolve_photo_candidates",
        lambda *a: (_ for _ in ()).throw(AssertionError("must not resolve")),
    )
    assert broll_assets._download_person("Jane Doe", out_dir) == "assets/broll/person-janedoe.jpg"
    assert (out_dir / "person-janedoe.jpg").read_bytes() == b"cached"


@pytest.mark.parametrize(
    ("identity", "candidates", "message"),
    [
        (None, [], "no Wikidata person matches 'Jane Doe'"),
        (IDENTITY, [], "no verified free photo"),
        (
            IDENTITY,
            [Candidate(title="x.jpg", origin="P18", url="u")],
            "1 candidate(s), none downloadable",
        ),
    ],
)
def test_unresolvable_person_writes_nothing(
    people: Path,
    out_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    identity,
    candidates,
    message: str,
) -> None:
    _serve(monkeypatch, identity, candidates, {"u": b"not an image"})

    assert broll_assets._download_person("Jane Doe", out_dir) is None
    assert message in capsys.readouterr().out
    assert list(people.iterdir()) == []
    assert list(out_dir.iterdir()) == []
