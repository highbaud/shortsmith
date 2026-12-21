"""Place, tweet, X, and web discovery providers with their verification."""
from __future__ import annotations

import json
import subprocess
import sys
import types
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

from shortsmith._process import SOURCE_TIMEOUT_S
from shortsmith.rendering import source_broll as sb
from shortsmith.rendering import source_discovery


@pytest.fixture
def grok_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tools = tmp_path / "grok installation"
    tools.mkdir()
    grok = tools / ("grok.exe" if sys.platform == "win32" else "grok")
    grok.write_bytes(b"mocked process boundary")
    grok.chmod(0o755)
    (tools / "wscript.exe").write_bytes(b"mocked process boundary")
    monkeypatch.setenv("PATH", str(tools))
    # The Windows hidden route needs this launcher; do not depend on the dev machine having one.
    home = tmp_path / "home"
    (home / "Documents" / "Codex").mkdir(parents=True)
    (home / "Documents" / "Codex" / "run-hidden.vbs").write_text("mocked process boundary")
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    return grok


def place_routes(monkeypatch: pytest.MonkeyPatch, *, ambiguous: bool = False, license_name: str = "CC BY-SA 4.0") -> list[str]:
    place = entity("New York City", P625=[claim({"latitude": 40.71, "longitude": -74.0})],
                   P18=[claim("NYC.jpg")])
    return routes(monkeypatch, {
        "wbsearchentities": {"search": [{"id": "Q60"}] + ([{"id": "Q61"}] if ambiguous else [])},
        "wbgetentities": {"entities": {"Q60": place, **({"Q61": place} if ambiguous else {})}},
        "imageinfo": {"query": {"pages": {"1": {"imageinfo": [{
            "url": "https://upload.wikimedia.org/NYC.jpg",
            "descriptionurl": "https://commons.wikimedia.org/wiki/File:NYC.jpg",
            "extmetadata": {"LicenseShortName": {"value": license_name},
                            "Artist": {"value": "<a>Original photographer</a>"}},
        }]}}}},
    })


def test_places_discover_transcript_name_and_use_its_own_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = place_routes(monkeypatch)
    captures = capture(monkeypatch)
    words = [{"text": "New York City", "start": 2, "end": 3}]
    slides = sb.generate(tmp_path, words, GAPS, sources="places")
    assert len(slides) == 1
    assert slides[0]["provenance"]["qid"] == "Q60"
    assert slides[0]["provenance"]["attribution"] == "Original photographer"
    assert captures[0][0] == "https://upload.wikimedia.org/NYC.jpg"
    assert any("NYC.jpg" in call for call in calls)


@pytest.mark.parametrize("ambiguous,license_name", [(True, "CC BY-SA 4.0"), (False, "All rights reserved")])
def test_ambiguous_or_unlicensed_place_is_reviewed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ambiguous: bool, license_name: str) -> None:
    place_routes(monkeypatch, ambiguous=ambiguous, license_name=license_name)
    captures = capture(monkeypatch)
    assert sb.generate(tmp_path, [{"text": "New York City", "start": 2, "end": 3}], GAPS, sources="places") == []
    assert not captures


def test_named_place_cannot_resolve_to_neighboring_entity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["places"], items=[{"kind": "places", "query": "Ripple", "qid": "Q60"}])
    place_routes(monkeypatch)
    assert sb.generate(tmp_path, WORDS, GAPS) == []


def tweet_routes(monkeypatch: pytest.MonkeyPatch, *, author: str = "Ripple", text: str = "Ripple announced payments.") -> None:
    routes(monkeypatch, {"oembed": {
        "author_url": "https://twitter.com/" + author, "author_name": author,
        "html": '<blockquote><p>' + text + '</p><a href="https://twitter.com/Ripple/status/1500000000000000000">Date</a></blockquote>',
    }})


def tweet_item(**kwargs: object) -> dict:
    return {"kind": "tweets", "query": "Ripple announced payments", "url": "https://x.com/Ripple/status/1500000000000000000",
            "quote": "Ripple announced payments.", **kwargs}


def test_original_public_tweet_is_verified_then_captured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["tweets"], items=[tweet_item()])
    tweet_routes(monkeypatch)
    captures = capture(monkeypatch)
    slides = sb.generate(tmp_path, WORDS, GAPS)
    assert len(slides) == 1
    assert slides[0]["source_label"] == "@Ripple"
    assert slides[0]["provenance"]["date"] == "2022-03-05"
    assert captures == [("https://x.com/Ripple/status/1500000000000000000", {"quote": "Ripple announced payments."})]
    assert "X discovery" in (tmp_path / sb.REVIEW).read_text()


@pytest.mark.parametrize("overrides,author,text", [
    ({}, "OtherAuthor", "Ripple announced payments."),
    ({}, "Ripple", "A different original post."),
    ({"url": "https://x.com/Ripple"}, "Ripple", "Ripple announced payments."),
    ({"url": "https://attacker.test/Ripple/status/1500000000000000000"}, "Ripple", "Ripple announced payments."),
    ({"date": "2020-01-01"}, "Ripple", "Ripple announced payments."),
])
def test_false_tweet_candidates_are_not_inserted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict, author: str, text: str) -> None:
    manifest(tmp_path, enabled=["tweets"], items=[tweet_item(**overrides)])
    tweet_routes(monkeypatch, author=author, text=text)
    assert sb.generate(tmp_path, WORDS, GAPS) == []


def test_provider_failure_keeps_explicit_sources_working(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Client:
        def __init__(self, **kwargs: object) -> None:
            raise RuntimeError("provider unavailable")

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Client))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch)
    capture(monkeypatch)
    assert len(sb.generate(tmp_path, WORDS, GAPS)) == 1
    assert "provider unavailable" in (tmp_path / sb.REVIEW).read_text()


def test_web_discovery_rejects_hallucinated_uncited_source_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Client:
        messages: object

        def __init__(self) -> None:
            self.messages = self

        def create(self, **kwargs: object) -> object:
            assert kwargs["tools"][0]["name"] == "web_search"
            payload = {"content": [
                {"type": "text", "text": json.dumps([item(), item(url="https://ripple.com/news/invented")])},
                {"type": "web_search_tool_result", "content": [
                    {"type": "web_search_result", "url": "https://ripple.com/news/release"}]},
            ]}
            return types.SimpleNamespace(model_dump=lambda: payload)

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Client))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    official(monkeypatch)
    capture(monkeypatch)
    slides = sb.generate(tmp_path, WORDS, GAPS, sources="press")
    assert [slide["source_url"] for slide in slides] == ["https://ripple.com/news/release"]


def test_capitalized_person_name_is_not_guessed_to_be_a_place(tmp_path: Path) -> None:
    words = [{"text": "Jordan said payments are fast", "start": 2, "end": 4}]
    assert sb.generate(tmp_path, words, GAPS, sources="places") == []
    assert json.loads((tmp_path / sb.REVIEW).read_text())["items"] == []


def test_place_location_grammar_finds_exact_named_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    place_routes(monkeypatch)
    capture(monkeypatch)
    slides = sb.generate(tmp_path, [{"text": "We met in New York City", "start": 2, "end": 3}], GAPS, sources="places")
    assert slides[0]["source_label"] == "New York City"


def test_grok_worker_uses_requested_low_cost_research_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, grok_runtime: Path,
) -> None:
    source, dest = tmp_path / "input.json", tmp_path / "output.json"
    source.write_text(json.dumps({"prompt": "Search X (Twitter) for original Ripple posts"}))
    calls = []
    deadlines = []

    def run(command: list[str], **kwargs: object) -> object:
        calls.append(command)
        deadlines.append(kwargs["timeout"])
        return types.SimpleNamespace(returncode=0, stdout="[]")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", ["source_discovery", "--grok-worker", str(source), str(dest)])
    assert source_discovery.main() is None
    assert calls[0][:6] == [str(grok_runtime), "--single", "--model", "grok-build", "--reasoning-effort", "low"]
    assert json.loads(dest.read_text()) == {"stdout": "[]", "returncode": 0}
    assert deadlines == [SOURCE_TIMEOUT_S]


def test_x_discovery_proposes_real_posts_through_hidden_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, grok_runtime: Path,
) -> None:
    prompts = []

    def run(command: list[str], **kwargs: object) -> object:
        if Path(command[0]).stem.lower() == "wscript":
            assert command[2:6] == [sys.executable, "-m", "shortsmith.rendering.source_discovery", "--grok-worker"]
            prompts.append(json.loads(Path(command[-2]).read_text())["prompt"])
            Path(command[-1]).write_text(json.dumps({"returncode": 0, "stdout": json.dumps([tweet_item()])}))
        else:
            prompts.append(command[-1])
        return types.SimpleNamespace(returncode=0, stdout=json.dumps([tweet_item()]))

    monkeypatch.setattr(source_discovery.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", run)
    tweet_routes(monkeypatch)
    capture(monkeypatch)
    slides = sb.generate(tmp_path, WORDS, GAPS, sources="tweets")
    assert slides[0]["source_url"] == "https://x.com/Ripple/status/1500000000000000000"
    assert "Search X (Twitter)" in prompts[0]
    assert '"word": "Ripple"' in prompts[0]


def test_tweet_account_name_cannot_verify_a_different_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest(tmp_path, enabled=["tweets"], items=[tweet_item(query="Ripple", quote="We funded a charity concert.")])
    tweet_routes(monkeypatch, text="We funded a charity concert.")
    assert sb.generate(tmp_path, WORDS, GAPS) == []
    assert "concrete event subject" in (tmp_path / sb.REVIEW).read_text()


def _hang(command: list[str], **kwargs: object) -> object:
    if Path(command[0]).stem.lower() == "wscript":
        # The hidden launcher has no deadline; its worker runs Grok under one.
        assert "timeout" not in kwargs
        source_discovery._worker(Path(command[-2]), Path(command[-1]))
        return types.SimpleNamespace(returncode=0)
    raise subprocess.TimeoutExpired(command, kwargs["timeout"])


def test_grok_timeout_is_exit_124_on_the_direct_path(
    monkeypatch: pytest.MonkeyPatch, grok_runtime: Path
) -> None:
    monkeypatch.setattr(subprocess, "run", _hang)
    assert source_discovery._grok_process("prompt").returncode == 124


@pytest.mark.skipif(sys.platform != "win32", reason="the hidden worker route is Windows only")
def test_grok_timeout_reads_as_exit_124_through_the_hidden_worker(
    monkeypatch: pytest.MonkeyPatch, grok_runtime: Path
) -> None:
    monkeypatch.setattr(subprocess, "run", _hang)
    with pytest.raises(RuntimeError, match=r"Grok discovery failed \(exit 124\)"):
        source_discovery._grok_hidden("prompt")
