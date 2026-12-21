"""Source switches, manifest validation, CLI argument, and no-work guards."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
from _source_broll_support import (  # noqa: F401
    GAPS,
    WORDS,
    manifest,
    no_live_providers,
)

from shortsmith.rendering import source_broll as sb


def test_switch_precedence_and_individual_kinds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert sb.enabled_sources(tmp_path) == frozenset()
    monkeypatch.setenv("SHORTSMITH_BROLL_SOURCES", "tweets,images")
    assert sb.enabled_sources(tmp_path) == {"tweets", "images"}
    manifest(tmp_path, enabled=["press"])
    assert sb.enabled_sources(tmp_path) == {"press"}
    assert sb.enabled_sources(tmp_path, "places") == {"places"}
    assert sb.enabled_sources(tmp_path, "all") == set(sb.KINDS)
    assert not sb.enabled_sources(tmp_path, "off")


@pytest.mark.parametrize("value", ["map", "all,press", "off,images", [1], None])
def test_invalid_switch_fails_clearly(value: object) -> None:
    with pytest.raises(ValueError, match="source|sources"):
        sb.parse_sources(value)


@pytest.mark.parametrize("value", [[], {"enabled": ["bad"]}, {"items": {}},
                                   {"items": [{"kind": "press"}]}, {"items": [{"kind": "bad", "query": "Ripple"}]}])
def test_malformed_manifest_fails_clearly(tmp_path: Path, value: object) -> None:
    (tmp_path / sb.MANIFEST).write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError):
        sb.enabled_sources(tmp_path)


def test_explicit_off_bypasses_broken_manifest_and_does_no_work(tmp_path: Path) -> None:
    path = tmp_path / sb.MANIFEST
    path.write_text("broken json", encoding="utf-8")
    assert sb.generate(tmp_path, WORDS, GAPS, sources="off") == []
    assert list(tmp_path.iterdir()) == [path]


def test_enabled_dry_run_does_no_api_capture_or_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    assert sb.generate(tmp_path, WORDS, GAPS, sources="all", dry_run=True) == []
    assert list(tmp_path.iterdir()) == []


def test_cli_argument_is_shared() -> None:
    parser = argparse.ArgumentParser()
    sb.add_source_argument(parser)
    assert parser.parse_args(["--sources", "places,press"]).sources == "places,press"
    assert parser.parse_args([]).sources is None


def test_empty_gaps_do_no_generation_work(tmp_path: Path) -> None:
    assert sb.generate(tmp_path, WORDS, [], sources="all") == []
    assert list(tmp_path.iterdir()) == []


def test_cli_rejects_unknown_source_before_work() -> None:
    parser = argparse.ArgumentParser()
    sb.add_source_argument(parser)
    with pytest.raises(SystemExit) as result:
        parser.parse_args(["--sources", "palces"])
    assert result.value.code == 2
