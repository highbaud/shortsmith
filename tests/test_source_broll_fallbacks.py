"""Online re-resolution of a changed cache, and the provenance save failure path."""

from __future__ import annotations

import logging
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


def test_modified_cache_is_resolved_again_online(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    calls = official(monkeypatch)
    captures = capture(monkeypatch)
    first = sb.generate(tmp_path, WORDS, GAPS)
    assert (len(calls), len(captures)) == (2, 1)
    (tmp_path / first[0]["src"]).write_bytes(PNG + b"changed")
    again = sb.generate(tmp_path, WORDS, GAPS)
    assert len(again) == 1
    assert (len(calls), len(captures)) == (4, 2)
    assert (tmp_path / again[0]["src"]).read_bytes() == PNG


def test_save_failure_logs_and_returns_no_slides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    manifest(tmp_path, enabled=["press"], items=[item()])
    official(monkeypatch)
    capture(monkeypatch)

    def fail(path: Path, value: dict) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(sb, "_write_json", fail)
    with caplog.at_level(logging.WARNING):
        assert sb.generate(tmp_path, WORDS, GAPS) == []
    assert "Source B-roll provenance could not be saved: disk full" in caplog.text
