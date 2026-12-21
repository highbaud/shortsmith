"""Pin scripts/build_sfx_index.py probing, scan, catalog output, and main()."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import pytest

import shortsmith.config
from scripts import build_sfx_index as bsi
from shortsmith._process import CLIP_TIMEOUT_S


class FakeTools:
    """Fake ffprobe/ffmpeg keyed by file name."""

    def __init__(self, probes: dict[str, str | int], levels: dict[str, str]) -> None:
        self.probes, self.levels = probes, levels
        self.calls: list[list[str]] = []
        self.timeouts: list[object] = []

    def __call__(self, cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        self.calls.append(cmd)
        self.timeouts.append(kwargs.get("timeout"))
        if cmd[0] == "ffprobe":
            result = self.probes.get(Path(cmd[-1]).name, "")
            if isinstance(result, int):
                raise subprocess.CalledProcessError(result, cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=result)
        name = Path(cmd[cmd.index("-i") + 1]).name
        return subprocess.CompletedProcess(cmd, 0, stderr=self.levels.get(name, ""))


def _probe(duration: str | None = "1.23456", rate: str | None = "44100", ch: int | None = 2) -> str:
    stream = {"duration": duration, "sample_rate": rate, "channels": ch}
    return json.dumps({"streams": [{k: v for k, v in stream.items() if v is not None}]})


def _levels(peak: str, mean: str) -> str:
    return f"[Parsed_volumedetect_0] mean_volume: {mean} dB\n[Parsed_volumedetect_0] max_volume: {peak} dB\n"


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch):
    def install(probes: dict, levels: dict) -> FakeTools:
        fake = FakeTools(probes, levels)
        monkeypatch.setattr(subprocess, "run", fake)
        monkeypatch.setattr(bsi, "resolve_executable", lambda name: name)
        return fake

    return install


def test_ffprobe_stats_parses_duration_rate_and_channels(tools, tmp_path: Path) -> None:
    tools({"a.wav": _probe()}, {})

    assert bsi.ffprobe_stats(tmp_path / "a.wav") == {
        "duration_s": 1.235,
        "sample_rate": 44100,
        "channels": 2,
    }


def test_ffprobe_stats_missing_fields_become_none(tools, tmp_path: Path) -> None:
    tools({"a.wav": _probe(duration=None, rate=None, ch=None)}, {})

    assert bsi.ffprobe_stats(tmp_path / "a.wav") == {
        "duration_s": None,
        "sample_rate": None,
        "channels": None,
    }


@pytest.mark.parametrize(
    "probe", [json.dumps({"streams": []}), "not json", _probe(duration="N/A"), 1]
)
def test_ffprobe_stats_returns_none_for_empty_bad_or_failed_probe(
    tools, tmp_path: Path, probe: str | int
) -> None:
    tools({"a.wav": probe}, {})

    assert bsi.ffprobe_stats(tmp_path / "a.wav") is None


def test_measure_levels_reads_peak_and_mean_from_volumedetect(tools, tmp_path: Path) -> None:
    tools({}, {"a.wav": _levels("-0.5", "-20.25")})

    assert bsi.measure_levels(tmp_path / "a.wav") == {"peak_dbfs": -0.5, "mean_dbfs": -20.25}


def test_probe_and_levels_pass_the_clip_deadline(tools, tmp_path: Path) -> None:
    fake = tools({"a.wav": _probe()}, {"a.wav": _levels("-1.0", "-9.0")})

    bsi.ffprobe_stats(tmp_path / "a.wav")
    bsi.measure_levels(tmp_path / "a.wav")

    assert fake.timeouts == [CLIP_TIMEOUT_S, CLIP_TIMEOUT_S]


def test_timed_out_probe_and_level_check_are_unknown_not_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def hung(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(subprocess, "run", hung)
    monkeypatch.setattr(bsi, "resolve_executable", lambda name: name)

    assert bsi.ffprobe_stats(tmp_path / "a.wav") is None
    assert bsi.measure_levels(tmp_path / "a.wav") == {"peak_dbfs": None, "mean_dbfs": None}


def test_measure_levels_without_volumedetect_output_is_none(tools, tmp_path: Path) -> None:
    tools({}, {})

    assert bsi.measure_levels(tmp_path / "a.wav") == {"peak_dbfs": None, "mean_dbfs": None}


@pytest.fixture
def library(tmp_path: Path) -> Path:
    root = tmp_path / "sfx"
    (root / "pack").mkdir(parents=True)
    (root / "swipe-one.wav").write_bytes(b"12345")
    (root / "pack" / "Gong.MP3").write_bytes(b"123")
    (root / "weird.flac").write_bytes(b"1")
    (root / "notes.txt").write_text("skip me")
    (root / "index.json").write_text("{}")
    return root


def _library_tools(tools) -> FakeTools:
    return tools(
        {
            "swipe-one.wav": _probe("0.4", "48000", 1),
            "Gong.MP3": _probe("1.0", "44100", 2),
            "weird.flac": 1,
        },
        {"swipe-one.wav": _levels("-2.0", "-12.0"), "Gong.MP3": _levels("-10.5", "-30.0")},
    )


def test_scan_builds_one_sorted_entry_per_audio_file(tools, library: Path) -> None:
    _library_tools(tools)

    entries = bsi.scan(library)

    assert [e["path"] for e in entries] == ["pack/Gong.MP3", "swipe-one.wav", "weird.flac"]
    assert entries[0] == {
        "path": "pack/Gong.MP3",
        "filename": "Gong.MP3",
        "location": "pack",
        "size_bytes": 3,
        "duration_s": 1.0,
        "sample_rate": 44100,
        "channels": 2,
        "peak_dbfs": -10.5,
        "mean_dbfs": -30.0,
        "category": "impact",
        "duration_bucket": "medium",
        "loudness_bucket": "soft",
        "description": "medium soft impact",
        "suggested_slots": ["hook-impact"],
    }
    assert entries[1]["location"] == "raw"
    assert entries[1]["suggested_slots"] == ["whoosh", "swipe-in", "swipe-out", "hook-impact"]
    assert entries[1]["loudness_bucket"] == "loud"


def test_scan_keeps_file_with_failed_probe_using_unknown_fields(tools, library: Path) -> None:
    _library_tools(tools)

    weird = bsi.scan(library)[2]

    assert (weird["duration_s"], weird["sample_rate"], weird["channels"]) == (None, None, None)
    assert (weird["category"], weird["duration_bucket"], weird["suggested_slots"]) == (
        "unknown",
        "unknown",
        [],
    )
    assert weird["description"] == "unknown"


def _index(files: list[dict]) -> dict:
    return {
        "generated_at": "2026-01-02T03:04:05+00:00",
        "slot_definitions": bsi.SLOT_DEFINITIONS,
        "files": files,
    }


def _entry(name: str, slots: list[str], dur: float | None, peak: float | None, cat: str) -> dict:
    return {
        "filename": name,
        "location": "raw",
        "duration_s": dur,
        "peak_dbfs": peak,
        "category": cat,
        "suggested_slots": slots,
    }


def test_catalog_groups_files_by_first_slot_sorted_by_duration(tmp_path: Path) -> None:
    dst = tmp_path / "CATALOG.md"
    bsi.write_catalog_md(
        _index(
            [
                _entry("long.wav", ["whoosh", "swipe-in"], 0.9, -6.0, "whoosh"),
                _entry("short.wav", ["whoosh"], 0.3, 2.0, "whoosh"),
                _entry("mystery.wav", [], None, None, "unknown"),
            ]
        ),
        dst,
    )

    text = dst.read_text(encoding="utf-8")

    assert "3 files indexed._" in text
    assert (
        "| `whoosh` | Generic transition fallback (cut seams, reorders). | 0.30\u20131.00s | -12 to -18 dB |"
        in text
    )
    assert "## whoosh  (2 candidates)\n" in text
    assert text.index("`short.wav`") < text.index("`long.wav`")
    assert "| `short.wav` | raw | 0.30s | +2.0 dB | whoosh | \u2014 |" in text
    assert "| `long.wav` | raw | 0.90s | -6.0 dB | whoosh | swipe-in |" in text
    assert "## unmapped  (1 candidate)\n" in text
    assert "| `mystery.wav` | raw | \u2014 | \u2014 | unknown | \u2014 |" in text
    assert "## ding" not in text  # empty slots get no section


def test_main_returns_one_when_sfx_dir_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(bsi, "SFX_DIR", tmp_path / "absent")

    with caplog.at_level(logging.ERROR, logger="sfx_index"):
        assert bsi.main() == 1

    assert "SFX_DIR does not exist" in caplog.text


def test_main_scans_parent_of_pack_and_writes_index_catalog_and_summary(
    tools, library: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _library_tools(tools)
    monkeypatch.setattr(bsi, "SFX_DIR", library / "pack")
    monkeypatch.setattr(shortsmith.config, "REPO_ROOT", library.parent)

    assert bsi.main() == 0

    index = json.loads((library / "index.json").read_text(encoding="utf-8"))
    assert index["version"] == 1
    assert index["root"] == "sfx"
    assert index["generated_at"].endswith("+00:00")
    assert [f["path"] for f in index["files"]] == ["pack/Gong.MP3", "swipe-one.wav", "weird.flac"]
    assert set(index["slot_definitions"]) == set(bsi.SLOT_DEFINITIONS)
    assert "3 files indexed." in (library / "CATALOG.md").read_text(encoding="utf-8")
    out = capsys.readouterr().out
    assert "Slot coverage (first-pick suggestions):" in out
    assert "  hook-impact    1\n" in out
    assert "  whoosh         1\n" in out
    assert "  unmapped       1\n" in out
    assert "  ding           0\n" in out


def test_main_uses_sfx_dir_itself_and_folder_name_when_outside_repo(
    tools, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "my-sfx"
    root.mkdir()
    (root / "ding.wav").write_bytes(b"1")
    tools({"ding.wav": _probe("0.5")}, {"ding.wav": _levels("-5.0", "-15.0")})
    monkeypatch.setattr(bsi, "SFX_DIR", root)
    monkeypatch.setattr(shortsmith.config, "REPO_ROOT", tmp_path / "elsewhere")

    assert bsi.main() == 0

    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    assert index["root"] == "my-sfx"
    assert index["files"][0]["suggested_slots"] == ["ding"]
