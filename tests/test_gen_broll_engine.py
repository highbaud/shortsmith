"""Which slide engine gen_broll.generate uses, with the Claude call faked."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from shortsmith.rendering import gen_broll


@pytest.fixture
def short_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("SHORTSMITH_BROLL_SOURCES", raising=False)
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "words.json").write_text(
        json.dumps([{"word": "hello", "start": 1.0, "end": 1.5}]), encoding="utf-8"
    )
    (tmp_path / "meta.json").write_text(
        json.dumps({"_shortsmith": {"duration": 20.0}}), encoding="utf-8"
    )
    return tmp_path


def _run(short_dir: Path, *, heuristic: bool) -> None:
    gen_broll.generate(short_dir, heuristic=heuristic, cap=6, dry_run=True, sources="off")


def test_claude_slides_are_used_when_the_key_is_set(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(
        gen_broll,
        "_gen_claude",
        lambda words, gaps: [{"type": "text", "title": "Hi", "start": 5.0, "end": 8.0}],
    )
    _run(short_dir, heuristic=False)
    out = caplog.text
    assert "-> 1 slide(s):" in out
    assert "5.0-8.0  text   Hi" in out


def test_claude_failure_falls_back_to_the_heuristic(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    def boom(words, gaps):
        raise RuntimeError("boom")

    monkeypatch.setattr(gen_broll, "_gen_claude", boom)
    _run(short_dir, heuristic=False)
    out = caplog.text
    assert "Claude failed (boom); falling back to heuristic" in out
    assert "-> 0 slide(s):" in out


@pytest.mark.parametrize(
    ("key", "heuristic", "notice"),
    [(None, False, True), (None, True, False), ("test-key", True, False)],
)
def test_heuristic_never_calls_claude(
    short_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    key: str | None,
    heuristic: bool,
    notice: bool,
) -> None:
    caplog.set_level(logging.INFO)
    if key:
        monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    monkeypatch.setattr(
        gen_broll, "_gen_claude", lambda *a: (_ for _ in ()).throw(AssertionError("no Claude"))
    )
    _run(short_dir, heuristic=heuristic)
    out = caplog.text
    assert ("ANTHROPIC_API_KEY not set; using heuristic engine" in out) is notice
    assert "-> 0 slide(s):" in out


def test_dry_run_prints_only_the_slide_json(
    short_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Progress lines go to the logger, so stdout is the JSON a caller can parse."""
    _run(short_dir, heuristic=True)

    assert json.loads(capsys.readouterr().out) == []
