"""Argument handling for the finalization library and its stable command.

We can't run the real Phase 0 / 1 / 2 (they need Remotion, ffmpeg, and
rendered shorts on disk), so we mock the phase functions and verify the CLI
flags route correctly.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from shortsmith.rendering import finalize, finalize_exports


@pytest.fixture(autouse=True)
def _stub_sfx_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend the SFX pack is loaded with one file per slot — sufficient for
    the arg-routing tests; the actual phase functions are mocked anyway.
    """
    monkeypatch.setattr(finalize.sfx, "load_sfx_map", lambda: {"swipe-in": [Path("x.wav")]})


@pytest.fixture(autouse=True)
def _isolated_render_dirs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """main() runs the disk guard, which would mkdir the real <kit>/renders."""
    monkeypatch.setattr(finalize_exports, "KIT_RENDERS", tmp_path / "renders")
    monkeypatch.setattr(finalize_exports, "ALL_DIR", tmp_path / "renders" / "_all")


def _run(*args) -> int:
    with patch.object(sys, "argv", ["finalize.py", *args]):
        return finalize.main()


def test_default_runs_all_three_phases() -> None:
    with patch.object(finalize, "phase0_remotion", return_value=0) as p0, \
         patch.object(finalize, "phase1_sfx", return_value=0) as p1, \
         patch.object(finalize, "phase2_consolidate", return_value=0) as p2:
        rc = _run()
    assert rc == 0
    p0.assert_called_once()
    p1.assert_called_once()
    p2.assert_called_once()


def test_skip_remotion_skips_phase_0() -> None:
    with patch.object(finalize, "phase0_remotion") as p0, \
         patch.object(finalize, "phase1_sfx", return_value=0) as p1, \
         patch.object(finalize, "phase2_consolidate", return_value=0) as p2:
        rc = _run("--skip-remotion")
    assert rc == 0
    p0.assert_not_called()
    p1.assert_called_once()
    p2.assert_called_once()


def test_skip_sfx_skips_phase_1_and_does_not_require_pack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # If sfx is skipped, an empty pack must NOT be an error.
    monkeypatch.setattr(finalize.sfx, "load_sfx_map", lambda: {})
    with patch.object(finalize, "phase0_remotion", return_value=0) as p0, \
         patch.object(finalize, "phase1_sfx") as p1, \
         patch.object(finalize, "phase2_consolidate", return_value=0) as p2:
        rc = _run("--skip-sfx")
    assert rc == 0
    p0.assert_called_once()
    p1.assert_not_called()
    p2.assert_called_once()


def test_skip_both_runs_only_consolidate() -> None:
    with patch.object(finalize, "phase0_remotion") as p0, \
         patch.object(finalize, "phase1_sfx") as p1, \
         patch.object(finalize, "phase2_consolidate", return_value=0) as p2:
        rc = _run("--skip-remotion", "--skip-sfx")
    assert rc == 0
    p0.assert_not_called()
    p1.assert_not_called()
    p2.assert_called_once()


def test_missing_pack_without_skip_sfx_returns_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(finalize.sfx, "load_sfx_map", lambda: {})
    rc = _run()  # no skip flag — must error
    assert rc == 1


def test_offline_sets_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    """--offline must set SHORTSMITH_BROLL_OFFLINE for the Phase 0 fetcher."""
    import os

    # Patch the real environment dict for the duration of this test so the
    # side effect doesn't leak into other tests.
    fake_env = dict(os.environ)
    fake_env.pop("SHORTSMITH_BROLL_OFFLINE", None)
    monkeypatch.setattr(os, "environ", fake_env)

    with patch.object(finalize, "phase0_remotion", return_value=0), \
         patch.object(finalize, "phase1_sfx", return_value=0), \
         patch.object(finalize, "phase2_consolidate", return_value=0):
        _run("--offline")

    assert fake_env.get("SHORTSMITH_BROLL_OFFLINE") == "1"


def test_phase0_finishes_every_short_then_fails_on_a_render_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from shortsmith.rendering import apply_remotion

    good, bad = tmp_path / "short-01-good", tmp_path / "short-02-bad"
    rendered = []

    def render(proj: Path, **_kwargs) -> Path:
        if proj == bad:
            raise RuntimeError("bundle crashed")
        rendered.append(proj)
        return proj / "renders" / "final_remotion.mp4"

    monkeypatch.setattr(finalize, "_clear_remotion_cache", lambda: None)
    monkeypatch.setattr(finalize_exports, "scoped_projects", lambda _slugs: [(tmp_path, bad), (tmp_path, good)])
    monkeypatch.setattr(apply_remotion, "apply_remotion", render)
    monkeypatch.delenv("SHORTSMITH_BROLL_SOURCES", raising=False)
    with pytest.raises(RuntimeError, match="Remotion render failed for: short-02-bad"):
        finalize.phase0_remotion("minimal")
    assert rendered == [good]
